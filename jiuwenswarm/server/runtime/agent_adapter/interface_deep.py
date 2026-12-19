# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""JiuWenSwarm Deep Adapter - 基于 openjiuwen DeepAgent 的适配器实现.

此模块实现 AgentAdapter 协议，封装 Deep SDK 的所有专属逻辑。
公共编排逻辑（session 队列、Skills 路由、heartbeat 等）由 Facade 层处理。
"""

from __future__ import annotations

import asyncio
import copy
import hashlib
import json
import logging
import os
import platform
import re
import subprocess
import threading
import time
from collections import Counter
from contextlib import aclosing
from contextvars import ContextVar, Token
from dataclasses import dataclass, replace
from pathlib import Path
from shutil import which
from typing import TYPE_CHECKING, Any, AsyncIterator, Callable, List, Optional, Tuple

if TYPE_CHECKING:
    from openjiuwen.harness.schema.config import SubAgentConfig
    from openjiuwen.harness.schema.interaction import InteractionOutputStream
    from jiuwenswarm.agents.harness.common.auto_harness import AutoHarnessService
    from jiuwenswarm.server.runtime.agent_config_service import AgentDefinition

import yaml
from openjiuwen.core.context_engine.schema.config import ContextEngineConfig
from openjiuwen.core.foundation.kv_cache import KVCacheAffinityConfig
from openjiuwen.core.foundation.llm import ModelRequestConfig, ModelClientConfig, Model
from openjiuwen.core.foundation.llm.utils.provider_utils import is_openai_account_provider
from openjiuwen.core.foundation.store.base_embedding import EmbeddingConfig
from openjiuwen.core.foundation.tool import ToolCard, McpServerConfig
from openjiuwen.core.common.logging import server_logger
from openjiuwen.core.runner import Runner
from openjiuwen.core.session.checkpointer import CheckpointerFactory
from openjiuwen.core.session.checkpointer.checkpointer import CheckpointerConfig
from openjiuwen.core.session.checkpointer.persistence import PersistenceCheckpointerProvider
from openjiuwen.core.single_agent import AgentCard, ReActAgentConfig
from openjiuwen.core.single_agent.rail.base import AgentCallbackContext, AgentRail
from openjiuwen.core.single_agent.interrupt.state import INTERRUPTION_KEY
from openjiuwen.core.sys_operation import (
    SysOperation,
    SysOperationCard,
    OperationMode,
)
from openjiuwen.core.sys_operation.cwd import init_cwd
from openjiuwen.harness import (
    AudioModelConfig,
    DeepAgent,
    DeepAgentConfig,
    VisionModelConfig,
)
from openjiuwen.harness.factory import create_deep_agent
from openjiuwen.harness.prompts import PromptSection, resolve_language
from openjiuwen.harness.subagent_types import GENERAL_PURPOSE_TYPE
from openjiuwen.harness.rails import (
    LLMRetryRail,
    SkillUseRail,
    TaskPlanningRail,
    SecurityRail,
    SkillEvolutionRail,
    EvolutionInterruptRail,
    SkillCreateRail,
    SubagentRail,
    SysOperationRail,
    HeartbeatRail,
    MemoryRail,
    configure_skill_evolution_runtime,
    unconfigure_skill_evolution,
)
from openjiuwen.harness.rails.evolution import EvolutionReviewRuntime
from openjiuwen.harness.rails.context_engineer.context_assemble_rail import ContextAssembleRail
from openjiuwen.harness.rails.context_engineer.context_processor_rail import ContextProcessorRail
from openjiuwen.harness.subagents.browser_agent import build_browser_agent_config
from openjiuwen.harness.subagents.research_agent import build_research_agent_config
from openjiuwen.harness.tools import (
    WebFetchWebpageTool,
    WebFreeSearchTool,
    WebPaidSearchTool,
    create_audio_tools,
    create_vision_tools,
)
from openjiuwen.harness.goal.schema import GoalOperationError, GoalStatus
from openjiuwen.harness.schema.interaction import (
    InteractionEventType,
    InputDispatchMode,
    SendInputRequest,
)

GOAL_UPDATED_EVENT_TYPE = InteractionEventType.GOAL_UPDATED.value
_ERROR_EVENT = getattr(InteractionEventType, "EXECUTION_ERROR", None)
if _ERROR_EVENT is None:
    _ERROR_EVENT = getattr(InteractionEventType, "RUNTIME_ERROR")
ERROR_EVENT_TYPE = _ERROR_EVENT.value

try:
    from openjiuwen.harness.tools import is_paid_search_enabled
except ImportError:  # Compatibility with older agent-core versions.
    try:
        from openjiuwen.harness.tools.web_tools import is_paid_search_enabled
    except ImportError:

        def is_paid_search_enabled() -> bool:
            api_key_envs = (
                "BOCHA_API_KEY",
                "PERPLEXITY_API_KEY",
                "SERPER_API_KEY",
                "JINA_API_KEY",
            )
            for key in api_key_envs:
                if str(os.environ.get(key, "") or "").strip():
                    return True
            return False


from openjiuwen.harness.workspace.workspace import Workspace, WorkspaceNode

from jiuwenswarm.agents.harness.team.a2x.a2x_registry_runtime import (
    init_a2x_client,
    register_blank_agent_if_teammate,
    resolve_a2x_config,
)
from jiuwenswarm.agents.harness.common.browser_defaults import (
    DEFAULT_BROWSER_AGENT_MAX_ITERATIONS,
)
from jiuwenswarm.agents.harness.common.tools.cron.cron_runtime import CronRuntimeBridge
from jiuwenswarm.agents.harness.common.rails.interrupt.interrupt_helpers import (
    SKILL_EVOLUTION_APPROVAL_SCHEMA,
    apply_permission_trusted_dirs,
    build_permission_rail,
    convert_interactions_to_ask_user_question,
)
from jiuwenswarm.agents.harness.common.tools.todo_compat import (
    CompatibleTodoModifyTool,
    install_todo_modify_compat_patch,
)
from jiuwenswarm.agents.harness.common.prompt.prompt_builder import (
    build_agent_identity_prompt,
    build_work_system_prompt_sections,
)
from jiuwenswarm.agents.harness.common.rails import (
    BrowserTaskPromptRail,
    IdentityRail,
    JiuSwarmStreamEventRail,
    InvocationContextRail,
    MultimodalImageRail,
    OrderedContextAssembleRail,
    ResponsePromptRail,
    RuntimePromptRail,
    StructuredAskUserRail,
    SymphonyOrchestrationRail,
    XiaoyiDefaultToolVisibilityRail,
)
from jiuwenswarm.agents.harness.common.rails.openclaw_history_rail import (
    OpenClawHistoryRail,
)
from jiuwenswarm.common.app_version import xiaoyi_ask_user_tabs_supported
from jiuwenswarm.common.invocation_context.codec import attach_invocation_context
from jiuwenswarm.server.runtime.session.openclaw_runtime_history import (
    OPENCLAW_HISTORY_ENABLED,
)
from jiuwenswarm.server.invocation_context_builder import build_invocation_context
from jiuwenswarm.agents.harness.common.rails.execution_guard import (
    CircuitBreakerRail,
    CircuitBreakerConfig,
    ModelResponseGuardRail,
)
from jiuwenswarm.common.config import get_model_names
from jiuwenswarm.common.xiaoyi_reference import resolve_append_reference_enabled
from jiuwenswarm.agents.harness.common.rails.cspl import CsplConfig, CsplSentinelRail
from jiuwenswarm.agents.harness.common.rails.todo_progress_rail import TodoProgressRail
from jiuwenswarm.agents.harness.common.rails.todo_policy import build_product_task_planning_kwargs
from jiuwenswarm.common.hooks_config import load_hooks_config
from jiuwenswarm.common.log_preview import preview_text
from jiuwenswarm.server.runtime.agent_adapter.assembly_hooks import (
    AssemblyPoint,
    run_assembly_hooks,
)
from jiuwenswarm.common.stage_timer import StageTimer
from jiuwenswarm.common.tool_ownership import mark_stateless, register_tool, unregister_tool
from jiuwenswarm.server.hooks.user_hook_rail import UserHookRail
from jiuwenswarm.common.invocation_context.model_trace import TraceAwareModel
from jiuwenswarm.common.billing_client import (
    ROUTING_INJECTED_METADATA_KEY,
    report_new as billing_report_new,
    report_terminal as billing_report_terminal,
)
from jiuwenswarm.server.xiaoyi_invocation import get_xiaoyi_trace_header_exporters
from jiuwenswarm.agents.harness.common.rails.permissions.owner_scopes import (
    TOOL_PERMISSION_CONTEXT,
    setup_permission_context,
    cleanup_permission_context,
)
from jiuwenswarm.agents.harness.common.memory.config import (
    clear_config_cache,
    get_memory_mode,
    is_proactive_memory,
)
from jiuwenswarm.agents.harness.common.memory.external_memory_config import (
    get_external_memory_config, is_builtin_memory_enabled,
)
from jiuwenswarm.agents.harness.common.memory.workspace import configure_workspace_memory  # noqa: E402
from jiuwenswarm.common.model_config_validation import is_placeholder_api_base
from jiuwenswarm.common.model_capabilities import ImageCapabilityPolicy, model_identity, resolve_image_support  # noqa: E402
from jiuwenswarm.agents.harness.common.rails.permissions.tool_permission_context import TOOL_PERMISSION_CHANNEL_ID
from jiuwenswarm.agents.harness.common.channel_runtime_context import (
    CURRENT_CHANNEL_ID,
    CURRENT_SESSION_ID,
)
from jiuwenswarm.server.runtime.session.session_metadata import build_server_push_message
from jiuwenswarm.server.runtime.session.session_history import (
    append_history_record,
    flush_history_writes_async,
    load_history_records,
)
from jiuwenswarm.server.runtime.skill.skill_manager import SkillManager
from jiuwenswarm.server.runtime.agent_adapter.expert_capability import (
    ExpertCapabilityMixin,
)
from jiuwenswarm.server.runtime.agent_adapter.skill_rail_reconcile import (
    ReconcilingSkillUseRail,
)
from jiuwenswarm.server.runtime.agent_adapter.evolution_helpers import (
    EVOLUTION_ACCEPT_LABELS,
    EVOLUTION_EXECUTE_LABELS,
    EvolutionPushContext,
    REGULAR_EVOLUTION_SLASH_WARNING_PHRASES,
    TEAM_EVOLUTION_EVENT_TIMEOUT_SEC,
    TEAM_EVOLUTION_HIDDEN_TERMINAL_STAGES,
    TEAM_EVOLUTION_IDLE_SLEEP_SEC,
    TEAM_EVOLUTION_NOOP_STAGES,
    approve_evolution_records,
    answers_select_option,
    approved_record_ids_from_answers,
    build_evolution_status_update,
    evolution_outcome_from_event,
    evolution_meta_from_params,
    evolution_slash_command_name,
    evolution_slash_result,
    is_evolution_approval_event,
    is_evolution_outcome_event,
    push_evolution_event,
    push_evolution_progress,
    push_evolution_status,
    record_ids_from_pending_approval,
    reject_evolution_records,
    resolve_evolution_event_timeout_sec,
    team_evolution_terminal_progress,
    terminal_stage,
    visible_evolution_progress_from_events,
    visible_regular_evolution_start_progress,
)
from jiuwenswarm.server.runtime.agent_adapter.evolution_slash import (
    EvolutionSlashContext,
    handle_evolution_slash_command,
)
from jiuwenswarm.server.utils.stream_utils import (
    parse_ask_user_question_payload,
    parse_stream_chunk as parse_common_stream_chunk,
)
from jiuwenswarm.agents.harness.common.tools.multimodal_config import (
    apply_audio_model_config_from_yaml,
    apply_image_gen_model_config_from_yaml,
    apply_video_model_config_from_yaml,
    build_vision_model_config,
    complete_multimodal_model_configured,
)
from jiuwenswarm.agents.harness.common.tools.video_tools import video_understanding

from jiuwenswarm.agents.harness.common.tools import (
    SendFileToolkit,
    SendHtmlCardToolkit,
    XiaoyiAppendReferenceToolkit,
    SkillRetrievalToolkit,
    SkillToolkit,
    is_skill_retrieval_enabled,
    SymphonyToolkit,
)
from jiuwenswarm.agents.harness.common.rails.skill_retrieval_prompt_rail import (
    SkillRetrievalPromptRail,
)
from jiuwenswarm.agents.harness.common.rails.background_notification_rail import (
    BackgroundTaskNotificationRail,
)
from jiuwenswarm.symphony.config import load_symphony_config
from jiuwenswarm.agents.harness.common.tools.acp_output_tools import get_tools as get_acp_output_tools
from jiuwenswarm.agents.harness.common.tools.multi_session_toolkits import MultiSessionToolkit
from jiuwenswarm.agents.harness.common.tools.acp_chat import acp_chat
from jiuwenswarm.agents.harness.common.tools.background_tools import (
    bash_kill,
    bash_list,
    bash_output,
)
from jiuwenswarm.agents.harness.common.tools.invoke_meta.invoke_tool import InvokeTool
from jiuwenswarm.agents.harness.common.tools.invoke_meta.workspace_context import (
    set_effective_request_workspace_dir,
)
from jiuwenswarm.agents.harness.common.tools.xiaoyi_phone_tools import (
    get_user_location,
    create_note,
    search_notes,
    modify_note,
    create_calendar_event,
    search_calendar_event,
    search_contact,
    search_photo_gallery,
    upload_photo,
    search_file,
    upload_file,
    call_phone,
    send_sms,
    search_message,
    create_alarm,
    search_alarms,
    modify_alarm,
    delete_alarm,
    query_collection,
    add_collection,
    delete_collection,
    save_media_to_gallery,
    save_file_to_file_manager,
    convert_timestamp_to_utc8_time,
    view_push_result,
    xiaoyi_gui_agent,
    image_reading,
    huawei_id_tool,
)
from jiuwenswarm.common.config import (
    get_config,
    is_dynamic_experts_enabled,
    get_default_models,
    get_evolution_auto_scan_enabled,
    get_evolution_review_trigger_enabled,
    get_evolution_auto_save_enabled,
    get_evolution_signal_trigger_enabled,
    get_progressive_tool_always_visible_tools,
    get_progressive_tool_default_visible_tools,
    get_progressive_tool_enabled,
    get_sandbox_endpoint,
    get_sandbox_runtime,
    get_sandbox_startup_mode,
    get_skill_create_enabled,
    merge_connector_excluded_commands,
    resolve_env_vars,
)
from jiuwenswarm.common.mcp_config import (
    build_mcp_server_config,
    extract_enabled_mcp_server_entries,
    preflight_mcp_server_reachable,
)
from jiuwenswarm.common.mcp_call_timeout_patch import apply_mcp_call_timeout_patch
from jiuwenswarm.common.mcp_register_failsoft_patch import apply_mcp_register_failsoft_patch
from jiuwenswarm.common.reasoning_injector import build_reasoning_model_request_kwargs
from jiuwenswarm.server.runtime.agent_adapter.sysop_builder import (
    build_filesystem_policy,
    create_local_sysop_card,
    create_sandbox_sysop_card,
)
from jiuwenswarm.agents.harness.common.auto_harness.service import _HARNESS_PACKAGES_FILE
from jiuwenswarm.agents.harness.common.plugins.rail_manager import get_rail_manager
from jiuwenswarm.gateway.cron import CronTargetChannel
from jiuwenswarm.common.schema.agent import AgentRequest, AgentResponse, AgentResponseChunk
from jiuwenswarm.common.schema.message import ReqMethod
from jiuwenswarm.common.utils import (
    get_agent_skills_dir,
    get_agent_workspace_dir,
    get_checkpoint_dir,
    get_default_project_session_workspace_dir,
    get_env_file,
    get_runtime_state_path,
    reset_free_search_runtime_flags,
)
from jiuwenswarm.dotenv_early import load_dotenv_runtime

load_dotenv_runtime(dotenv_path=get_env_file(), override=True)
reset_free_search_runtime_flags()
TodoModifyTool = CompatibleTodoModifyTool
install_todo_modify_compat_patch()

_react_config = get_config().get("react", {})

_CRON_TOOL_CHANNEL_ID: ContextVar[str] = ContextVar(
    "cron_tool_channel_id",
    default=CronTargetChannel.WEB.value,
)
_CRON_TOOL_SESSION_ID: ContextVar[str | None] = ContextVar(
    "cron_tool_session_id",
    default=None,
)
_CRON_TOOL_METADATA: ContextVar[dict[str, Any] | None] = ContextVar(
    "cron_tool_metadata",
    default=None,
)
_CRON_TOOL_MODE: ContextVar[str | None] = ContextVar(
    "cron_tool_mode",
    default=None,
)
_CRON_TOOL_BOUND: ContextVar[bool] = ContextVar(
    "cron_tool_bound",
    default=False,
)


_HIDDEN_RUNTIME_TOOLS = frozenset({"video_understanding", "acp_chat"})


def _load_generate_image():
    """生图依赖（fastmcp、google.genai）留到真正注册工具时再导入。"""
    from jiuwenswarm.agents.harness.common.tools.image_tools import generate_image
    return generate_image


def _runtime_tool_is_disabled(tool_name: str) -> bool:
    """Return whether a runtime tool is hidden from the main agent."""
    return tool_name in _HIDDEN_RUNTIME_TOOLS


@dataclass(frozen=True, slots=True)
class _RuntimeCronContextTokens:
    channel: Token[str]
    session: Token[str | None]
    metadata: Token[dict[str, Any] | None]
    mode: Token[str | None]
    bound: Token[bool]
    shell: Token[str | None]


def get_runtime_tool_session_id() -> str | None:
    """Session id bound for the current agent tool invocation (ContextVar)."""
    return _CRON_TOOL_SESSION_ID.get()

logger = logging.getLogger(__name__)

# xiaoyi 渠道计费上报（common/billing_client.py）：NEW 在一轮 query 实际开跑前
# 派发（team/auto_harness/goal/slash 早退分支不触发），终态在流式/非流式 finally
# 收口派发；上报经 np://claw-billing 管道由桌面主进程拼接鉴权转发 fulfillment
#（task/status/update），trace 与本轮模型调用的 x-hag-trace-id 同值（裸核心段）。


def _maybe_report_xiaoyi_billing_new(request: Any, query: str, invocation: Any) -> None:
    """xiaoyi 渠道一轮 query 的 NEW 上报（fire-and-forget；每 core 只发一次，
    HITL 续跑同 core 不重复）。非 xiaoyi 渠道静默跳过——桌面对话与 cron 手动执行
    由桌面侧计费，gateway 调度 cron（channel_id=__cron__）由 scheduler._run_agent
    计费（同 common/billing_client.py 管道），本函数均不重复上报。
    桌面端在手机话题里续发时注入的回发寻址字段（带 ROUTING_INJECTED_METADATA_KEY
    标记）同样跳过：那一轮由桌面主进程计费，后端再报会让同一 interaction 出现
    两次终态（后到的 consumedPoints=0，气泡与账单金额不一致）。
    计费永不影响会话主路径（任何异常仅记日志）。
    """
    try:
        channel_id = str(getattr(request, "channel_id", "") or "").strip().lower()
        metadata = request.metadata if isinstance(request.metadata, dict) else {}
        if metadata.get(ROUTING_INJECTED_METADATA_KEY):
            return
        is_xiaoyi = (
            channel_id == "xiaoyi"
            or bool(metadata.get("xiaoyi_session_id"))
            or bool(metadata.get("xiaoyi_task_id"))
        )
        if not is_xiaoyi:
            return
        trace = getattr(invocation, "trace", None)
        core = getattr(trace, "trace_id", None) if trace is not None else None
        if not core:
            return
        billing_report_new(str(query or ""), str(core))
    except Exception:  # noqa: BLE001
        logger.debug("[billing] NEW 上报派发失败", exc_info=True)


def _report_xiaoyi_billing_terminal(
    invocation: Any,
    *,
    failed: bool,
    hitl_pending: bool,
    local_session_id: str | None = None,
    local_run_id: str | None = None,
) -> None:
    """xiaoyi 渠道计费的终态上报（FINISH/FAILED；fire-and-forget，不阻塞流收口）。

    守卫：HITL 挂起（等用户输入，语义未终结）跳过——续跑复用同 task_id（同 core），
    终态在续跑收口时发出；未上报过 NEW 的轮次（非 xiaoyi 渠道/早退/被禁用）
    由 billing_client.report_terminal 的登记守卫拦截，不发 orphan 终态。
    用户停止/中止（CancelledError）按 FAILED 收口（与桌面 aborted→FAILED 同口径）。

    local_session_id / local_run_id：桌面本地会话与轮次 id（手机入站轮次同样有），
    随内部头上送计费代理，代理从 FINISH 响应里取 consumedPoints 广播回渲染层，
    让桌面对话也能展示「点数消耗」。
    """
    try:
        if hitl_pending:
            return
        trace = getattr(invocation, "trace", None)
        core = getattr(trace, "trace_id", None) if trace is not None else None
        if not core:
            return
        billing_report_terminal(
            str(core),
            session_id=str(getattr(trace, "conversation_id", "") or ""),
            interaction_id=str(getattr(trace, "interaction_id", "") or ""),
            ok=not failed,
            local_session_id=local_session_id,
            local_run_id=local_run_id,
        )
    except Exception:  # noqa: BLE001 - 计费永不影响会话主路径
        logger.debug("[billing] 终态上报派发失败", exc_info=True)


def _billing_terminal_failed(
    *,
    billing_failed: bool,
    cancelled: bool = False,
    error_text: bool = False,
) -> bool:
    """一轮 query 收口的计费终态判定（纯函数，流式/非流式共用）。

    异常抛出、用户取消（CancelledError）、终端错误帧任一命中即 FAILED。
    注意：cron 调度轮次的取消不走这里（scheduler 按 FINISH 收口——任务生命周期
    取消与聊天「用户停止」语义不同，见 gateway/cron/scheduler.py 注释）。
    """
    return billing_failed or cancelled or error_text


_PERSISTENT_CHECKPOINTER_LOCK: asyncio.Lock | None = None
_PERSISTENT_CHECKPOINTER_LOCK_LOOP: asyncio.AbstractEventLoop | None = None
_PERSISTENT_CHECKPOINTER_LOCK_INIT = threading.Lock()
_PERSISTENT_CHECKPOINTER_READY = False


def _running_loop() -> asyncio.AbstractEventLoop | None:
    try:
        return asyncio.get_running_loop()
    except RuntimeError:
        return None


def _history_tail_lagged(
        synced_tail: str | None,
        session_id: str,
        exclude_request_id: str | None = None,
) -> bool:
    """同步指纹是否落后于磁盘尾。

    落后（True）时轮末不得把指纹推进到本轮 rid——会把未同步的历史段
    （典型：团队期记录不经默认 agent）永久跳过。读盘失败按未落后处理
    （保持旧行为，不冤枉正常轮次）。
    """
    try:
        from jiuwenswarm.server.runtime.session.session_history import (
            load_history_tail_request_id,
        )

        disk_tail = load_history_tail_request_id(
            session_id, exclude_request_id=exclude_request_id
        )
    except Exception:
        return False
    return bool(disk_tail) and synced_tail != disk_tail


async def _get_persistent_checkpointer_lock() -> asyncio.Lock:
    """Lazy-init or rebind the process-wide checkpointer lock to the running loop.

    ``asyncio.Lock`` binds to the loop of its first ``acquire()``; any later
    acquire from a different loop raises ``RuntimeError("... is bound to a
    different event loop")``. The first call may have happened on a transient
    loop (test harness, ephemeral worker) that is gone by the time AgentServer's
    main loop needs the lock. To stay correct under that drift we:

    1. Lazily construct the Lock inside the caller's running loop (guarded by a
       ``threading.Lock`` so concurrent first-acquires from different threads
       cannot create two Locks).
    2. Before returning, verify the Lock is still bound to the current loop. If
       it is bound to a dead/foreign loop, drop and rebuild it so the caller can
       re-acquire safely. This rebinding is also done under the threading guard.

    After ``_PERSISTENT_CHECKPOINTER_READY`` flips True no one acquires the lock,
    so rebinding is a no-op for the steady state.
    """
    global _PERSISTENT_CHECKPOINTER_LOCK, _PERSISTENT_CHECKPOINTER_LOCK_LOOP
    current = _running_loop()
    if current is None:
        raise RuntimeError(
            "_get_persistent_checkpointer_lock must be called from a running event loop"
        )
    with _PERSISTENT_CHECKPOINTER_LOCK_INIT:
        bound = _PERSISTENT_CHECKPOINTER_LOCK_LOOP
        if _PERSISTENT_CHECKPOINTER_LOCK is None or bound is None or bound is not current:
            if bound is not None and bound is not current and not bound.is_closed():
                logger.warning(
                    "[JiuWenSwarmDeepAdapter] _PERSISTENT_CHECKPOINTER_LOCK rebound: "
                    "old_loop=%r new_loop=%r (lock repr=%r)",
                    bound,
                    current,
                    _PERSISTENT_CHECKPOINTER_LOCK,
                )
            _PERSISTENT_CHECKPOINTER_LOCK = asyncio.Lock()
            _PERSISTENT_CHECKPOINTER_LOCK_LOOP = current
    return _PERSISTENT_CHECKPOINTER_LOCK

# Persistence identity of the single-agent card. It is the entity segment of
# every checkpointer key ("{session_id}:agent:{card_id}:..."), so it must stay
# constant across restarts; tool ownership is scoped separately, see
# ``JiuWenSwarmDeepAdapter._tool_owner_id``.
_AGENT_CARD_ID = "jiuwenswarm"

# Holder count per registered SysOperation id, keyed process-wide because
# ``Runner.resource_mgr`` is a process-global singleton. A local sys operation is
# owned by exactly one adapter (its card id is a fresh uuid), but a sandbox one is
# shared by every adapter resolving the same isolation key, so a single adapter's
# cleanup must not drop a registration a live sibling still uses. The count is a
# multiset of acquisitions: an adapter that rebuilds its agent onto the same id
# retains before it releases, so the entry never dips to zero in between.
#
# Scope: only adapters count here. Code that registers a SysOperation directly on
# ``Runner.resource_mgr`` (``auto_memory.extraction_runner``) stays outside this
# table, which is safe today because those ids are private to their creator and
# never resolve through ``_resolve_sys_operation``'s isolation-key reuse. Any new
# registrar that could share an id with an adapter must take a reference here too.
_SYS_OPERATION_REFCOUNTS: dict[str, int] = {}
_SYS_OPERATION_REFCOUNT_LOCK = threading.Lock()

_ACP_BLOCKED_DEFAULT_TOOL_NAMES = frozenset(
    {
        "read_file",
        "write_file",
        "edit_file",
        "bash",
        "code",
    }
)
_SKILL_RETRIEVAL_TOOL_NAMES = frozenset(
    {
        "skill_index_build",
        "skill_branch_explore",
        "skill_branch_peek",
    }
)
_XIAOYI_FETCH_WEBPAGE_DESCRIPTION = {
    "cn": (
        "抓取网页文本，返回状态码、标题和正文文本。可用于核实具体页面内容，不要只依赖摘要。"
        "可设置 max_chars=0 关闭截断，也可以调大 timeout_seconds 处理慢站点。"
        "适用场景：文档、博客、新闻、API 参考等普通网页。"
        "代码仓地址（GitHub/GitLab/Gitee/Gitcode/Bitbucket 等）一般不适合用本工具——"
        "网页只能看到渲染后的目录页；要读源码、看历史、跨文件搜索，"
        "更顺手的方式是用 shell 工具（bash 或 powershell）执行 `git clone` 拉到本地。"
    ),
    "en": (
        "Fetch webpage text content from a URL and return status, title, and plain text. "
        "Use it to verify a specific page instead of relying only on summaries. Set max_chars=0 "
        "to disable clipping and use a larger timeout_seconds for slow pages. "
        "Best fit: documentation, blog posts, news, API references, and similar general web content. "
        "Git repository URLs (GitHub/GitLab/Gitee/Gitcode/Bitbucket, etc.) are usually a poor fit; "
        "reading source, history, or searching across files is easier after a local `git clone` "
        "via the shell tool (bash or powershell)."
    ),
}


def _apply_xiaoyi_fetch_webpage_description(tool: Any, language: str) -> Any:
    """Replace upstream search-tool wording with the Xiaoyi Work entry point."""
    card = getattr(tool, "card", None)
    if card is not None and getattr(card, "name", "") == "fetch_webpage":
        card.description = _XIAOYI_FETCH_WEBPAGE_DESCRIPTION.get(
            language, _XIAOYI_FETCH_WEBPAGE_DESCRIPTION["en"]
        )
    return tool
# Total ``_update_runtime_config`` cost above which its per-stage breakdown is
# worth an INFO line. It runs once per turn ahead of the model call, so anything
# at this scale is directly visible in time-to-first-token.
_SLOW_RUNTIME_CONFIG_MS = 50.0

# Rail construction reports unconditionally: it happens once per agent, not per
# turn, so a line per cold start is not noise, and cold start is precisely the
# budget nobody can otherwise account for. The earlier 100 ms bar was above the
# real cost, which meant the breakdown never appeared at INFO on a normal run.
_SLOW_RAIL_BUILD_MS = 0.0

# Profiling escape hatch: overrides every stage-breakdown threshold, in
# milliseconds. Set it to 0 to report all breakdowns at INFO. The thresholds
# above are tuned to stay quiet on a healthy run, which is the wrong setting
# when the question is "where did this un-slow half second go".
_STAGE_LOG_THRESHOLD_ENV = "JIUWENSWARM_SLOW_STAGE_MS"


def _stage_breakdown_logger(total_ms: float, threshold_ms: float) -> Callable[..., None]:
    """Pick the level a stage breakdown should be reported at.

    Both branches go through ``server_logger`` on purpose. The quiet branch
    used to go to this module's standard-logging logger, which put it in a
    different sink running at INFO — so the sub-threshold breakdown, the one
    needed to explain time that is not obviously slow, was never visible
    anywhere.

    Args:
        total_ms: Measured total for the stage group.
        threshold_ms: Site-specific bar above which the breakdown is INFO.

    Returns:
        The logging callable to emit the breakdown with.
    """
    override = os.environ.get(_STAGE_LOG_THRESHOLD_ENV)
    if override is not None:
        try:
            threshold_ms = float(override)
        except ValueError:
            logger.warning(
                "[JiuWenSwarmDeepAdapter] ignoring non-numeric %s=%s",
                _STAGE_LOG_THRESHOLD_ENV,
                override,
            )
    return server_logger.info if total_ms >= threshold_ms else server_logger.debug


@dataclass(frozen=True)
class _GitSnapshot:
    """Git state as of a conversation's first turn, held for its whole life.

    Attributes:
        head: Raw ``HEAD`` file contents when the snapshot was taken. Checking
            it costs a file read rather than a subprocess, which is what makes
            it affordable to verify on every turn.
        branch: Current branch name, or "HEAD" when detached.
        status: ``git status --short`` output, capped at 50 lines.
        recent_commits: ``git log --oneline -5`` output.
    """

    head: str
    branch: str
    status: str
    recent_commits: str


def _read_git_head(head_file: str) -> str:
    """Read the HEAD pointer directly, without spawning git.

    Changes whenever the checkout moves — switching branches rewrites the
    symbolic ref, and a detached checkout writes a different commit id — while
    staying untouched by ordinary edits to the working tree. That makes it a
    cheap way to tell "the conversation moved to a different checkout" apart
    from "the user edited a file", which need opposite treatment: the former
    must invalidate the snapshot, the latter must not.

    Args:
        head_file: Absolute path to the git directory's HEAD file.

    Returns:
        Stripped file contents, or an empty string when it cannot be read —
        in which case the caller degrades to holding the snapshot as-is.
    """
    if not head_file:
        return ""
    try:
        return Path(head_file).read_text(encoding="utf-8").strip()
    except OSError:
        return ""


@dataclass(frozen=True)
class _StableGitFacts:
    """Git facts about a project that do not change between turns of a chat.

    Attributes:
        is_repo: Whether the directory is inside a git work tree.
        user_name: ``user.name`` from git config; empty when unset.
        main_branch: First of origin/main, origin/master, main, master that
            resolves; empty when none do.
        head_file: Absolute path to the git directory's HEAD file. Resolved via
            git so it is correct for a subdirectory, a worktree or a submodule,
            where it is nowhere near ``<project_dir>/.git/HEAD``.
    """

    is_repo: bool
    user_name: str
    main_branch: str
    head_file: str


_STABLE_GIT_FACTS: dict[str, _StableGitFacts] = {}
_STABLE_GIT_FACTS_LOCK = threading.Lock()


def _resolve_stable_git_facts(
    git_bin: str,
    project_dir: str,
    run_git: Callable[[list[str]], str],
) -> _StableGitFacts:
    """Resolve the per-project git facts once and reuse them afterwards.

    ``_write_runtime_state`` runs on every turn and used to spawn up to nine git
    subprocesses each time. Six of them answered questions whose answers cannot
    change while a conversation is in progress — whether the directory is a repo,
    who the committer is, and which of the four candidate names the main branch
    goes by — so they are resolved once per project directory. Branch, status and
    recent commits stay live, because those are exactly what changes while the
    user works.

    Args:
        git_bin: Resolved git executable, part of the cache key so a toolchain
            switch is not served a stale answer.
        project_dir: Directory the git commands run in.
        run_git: Callable running git in ``project_dir`` and returning stripped
            stdout, or an empty string on failure.

    Returns:
        The cached facts for this project directory.
    """
    cache_key = f"{git_bin}\0{project_dir}"
    with _STABLE_GIT_FACTS_LOCK:
        cached = _STABLE_GIT_FACTS.get(cache_key)
    if cached is not None:
        return cached

    is_repo = run_git(["rev-parse", "--is-inside-work-tree"]) == "true"
    user_name = ""
    main_branch = ""
    head_file = ""
    if is_repo:
        user_name = run_git(["config", "user.name"])
        for candidate in ("origin/main", "origin/master", "main", "master"):
            if run_git(["rev-parse", "--verify", "--quiet", candidate]):
                main_branch = candidate
                break
        git_dir = run_git(["rev-parse", "--absolute-git-dir"])
        if git_dir:
            head_file = str(Path(git_dir) / "HEAD")

    facts = _StableGitFacts(
        is_repo=is_repo,
        user_name=user_name,
        main_branch=main_branch,
        head_file=head_file,
    )
    with _STABLE_GIT_FACTS_LOCK:
        _STABLE_GIT_FACTS[cache_key] = facts
    return facts


@dataclass
class _RailBuildInfo:
    """One rail's construction recipe, shared by the agent and code rail sets.

    Attributes:
        attr_name: Adapter attribute the built rail is assigned to. Also names
            the rail in the build-timing breakdown, minus its leading underscore.
        build_func: Callable returning the rail instance, or None to skip it.
        params: Keyword arguments for ``build_func``; empty when omitted.
    """

    attr_name: str
    build_func: Callable
    params: dict = None

    def __post_init__(self):
        """Normalize the optional params mapping to an empty dict."""
        self.params = self.params or {}

# 统一 cron 工具名为 "cron"；legacy cron_* 名称保留在集合里作为安全网，
# 用于摘除旧版本注册残留 / 历史会话重放的工具卡片。
_CRON_TOOL_NAMES = frozenset(
    {
        "cron",
        "cron_list_jobs",
        "cron_get_job",
        "cron_create_job",
        "cron_update_job",
        "cron_delete_job",
        "cron_toggle_job",
        "cron_preview_job",
    }
)


def _set_skill_evolution_triggers(
    rail: Any,
    *,
    signal_trigger: bool,
    review_trigger: bool,
) -> None:
    rail.signal_trigger = signal_trigger
    rail.review_trigger = review_trigger


def _clean_heartbeat_content(content: str) -> str:
    """Remove HTML comments and blank lines from HEARTBEAT.md content."""
    cleaned_lines: list[str] = []
    for line in content.splitlines():
        stripped_line = line.strip()
        if stripped_line.startswith("<!--") and stripped_line.endswith("-->"):
            continue
        if stripped_line:
            cleaned_lines.append(stripped_line)
    return "\n".join(cleaned_lines)


def init_permission_engine(*_args: Any, **_kwargs: Any) -> None:
    """Legacy shim for tests/older call sites.

    The project now relies on openjiuwen's PermissionInterruptRail and does not
    require a standalone permission engine initialization step.
    """
    return None


def _mcc_looks_usable(mcc: dict) -> bool:
    """检查 model_client_config 是否包含有效的 API 凭据。"""
    api_base = str(mcc.get("api_base", "") or "").strip()
    if not api_base or is_placeholder_api_base(api_base):
        return False

    provider = mcc.get("client_provider", "")
    provider = getattr(provider, "value", provider)
    if is_openai_account_provider(str(provider or "")):
        return True

    api_key = str(mcc.get("api_key", "") or "").strip()
    return bool(api_key)


def parse_int(value: Any, default: int) -> int:
    """Parse integer-like values safely."""
    try:
        if value is None or value == "":
            return default
        return int(value)
    except (TypeError, ValueError):
        return default


def _resolve_completion_timeout(react_cfg: dict[str, Any] | None) -> float | None:
    """Resolve ``react.completion_timeout`` for ``create_deep_agent``.

    Missing key keeps the 3600s safety net. ``null`` / ``0`` / ``""`` mean
    unlimited (``wait_completion(timeout=None)``). Positive numbers are seconds.
    """
    raw = (react_cfg or {}).get("completion_timeout", 3600.0)
    if raw in (None, "", 0, 0.0):
        return None
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return 3600.0
    return None if value <= 0 else value


def _deep_agent_context_engine_config(react_cfg: dict[str, Any] | None) -> ContextEngineConfig:
    """供 ``create_deep_agent(..., context_engine_config=...)`` 使用（与 agent-core 集成测试方法二一致）。

    仅承接 ContextEngine 自身配置；KV cache affinity 由独立
    ``react.kv_cache_affinity_config`` 管理。
    """
    react_cfg = react_cfg or {}
    cec = react_cfg.get("context_engine_config")
    cec = cec if isinstance(cec, dict) else {}
    return ReActAgentConfig().context_engine_config.model_copy(
        update={
            "enable_reload": bool(cec.get("enable_reload", False)),
            "enable_openrouter_model_context_window_tokens": bool(
                cec.get("enable_openrouter_model_context_window_tokens", False)
            ),
            # 显式设置的上下文窗口上限；非法值回退 None（由 agent-core 按模型解析）
            "context_window_tokens": parse_int(cec.get("context_window_tokens"), None),
            # 上下文压缩 debug 落盘开关；目录缺省时由 agent-core 按
            # OPENJIUWEN_CONTEXT_DEBUG_DIR / workspace 默认路径解析
            "enable_context_debug": bool(cec.get("enable_context_debug", False)),
            "context_debug_dir": cec.get("context_debug_dir") or None,
        }
    )


def _model_provider(model: Any) -> str:
    for owner in (model, getattr(model, "_client", None)):
        model_client_config = getattr(owner, "model_client_config", None)
        provider = getattr(model_client_config, "client_provider", None)
        if provider is not None:
            return str(getattr(provider, "value", provider) or "").strip()
    return ""


def _api_type_for_provider(provider: Any) -> str:
    """根据模型 provider 推导 API 协议类型（仅用于 history 落盘标识，不含敏感信息）。"""
    name = str(getattr(provider, "value", provider) or "").strip()
    if not name:
        return ""
    if name == "Anthropic":
        return "anthropic-messages"
    if is_openai_account_provider(name):
        return "openai-responses"
    # OpenAI / DeepSeek / SiliconFlow / DashScope / OpenRouter / Affinity 等均走 chat/completions
    return "openai-completions"


def _deep_agent_kv_cache_affinity_config(
        react_cfg: dict[str, Any] | None,
        model: Model | None = None,
) -> KVCacheAffinityConfig:
    """Build the ReActAgent KV cache affinity config from jiuwenswarm config."""
    react_cfg = react_cfg or {}
    kv_cfg = react_cfg.get("kv_cache_affinity_config")
    kv_cfg = kv_cfg if isinstance(kv_cfg, dict) else {}
    affinity_enabled = bool(kv_cfg.get("enable_kv_cache_affinity", False))
    if affinity_enabled and model is not None:
        provider = _model_provider(model)
        if provider != "AscendAffinity":
            logger.warning(
                "[JiuWenSwarmDeepAdapter] KV cache affinity failed closed: "
                "model provider=%s requires=AscendAffinity",
                provider or "<empty>",
            )
            affinity_enabled = False
    return KVCacheAffinityConfig(
        enable_kv_cache_release=bool(kv_cfg.get("enable_kv_cache_release", False)),
        enable_kv_cache_affinity=affinity_enabled,
    )


def _build_context_assemble_rail() -> ContextAssembleRail | None:
    """Build ContextAssembleRail."""
    try:
        context_assemble_rail = OrderedContextAssembleRail()
        logger.info("[JiuWenSwarmDeepAdapter] ContextAssembleRail create success")
    except Exception as exc:
        logger.warning("[JiuWenSwarmDeepAdapter] ContextAssembleRail create failed: %s", exc)
        context_assemble_rail = None
    return context_assemble_rail


def _resolve_session_memory_config(context_engine_cfg: dict[str, Any]) -> dict[str, Any] | None:
    raw_config = (
        context_engine_cfg.get("session_memory_config")
        or context_engine_cfg.get("session_memory")
    )
    if raw_config is True:
        return {}
    if isinstance(raw_config, dict):
        return raw_config
    return None


def _build_context_processor_rail(config: dict[str, Any]) -> ContextProcessorRail | None:
    """Build ContextProcessorRail with user config.

    从配置中读取 processor 配置，传递给 ContextProcessorRail。

    Args:
        config: 配置字典
    """
    try:
        user_processors: List[Tuple[str, dict]] = []
        raw_context_engine_cfg = config.get("context_engine_config", {})
        context_engine_cfg = raw_context_engine_cfg if isinstance(raw_context_engine_cfg, dict) else {}
        session_memory_cfg = _resolve_session_memory_config(context_engine_cfg)

        image_window_cfg = context_engine_cfg.get("image_window_offloader_config", {})
        if isinstance(image_window_cfg, dict) and image_window_cfg:
            user_processors.append(("ImageWindowOffloader", image_window_cfg))

        offloader_cfg = context_engine_cfg.get("message_summary_offloader_config", {})
        if isinstance(offloader_cfg, dict) and offloader_cfg:
            user_processors.append(("MessageSummaryOffloader", offloader_cfg))

        auto_compression_cfg = context_engine_cfg.get("auto_compression")
        if not isinstance(auto_compression_cfg, dict):
            auto_compression_cfg = None

        compressor_cfg = context_engine_cfg.get("dialogue_compressor_config", {})
        if isinstance(compressor_cfg, dict) and (compressor_cfg or auto_compression_cfg is not None):
            user_processors.append((
                "DialogueCompressor",
                {**compressor_cfg, "auto_compression": auto_compression_cfg}
                if auto_compression_cfg is not None else compressor_cfg,
            ))

        current_round_cfg = context_engine_cfg.get("current_round_compressor_config", {})
        if isinstance(current_round_cfg, dict) and (current_round_cfg or auto_compression_cfg is not None):
            user_processors.append((
                "CurrentRoundCompressor",
                {**current_round_cfg, "auto_compression": auto_compression_cfg}
                if auto_compression_cfg is not None else current_round_cfg,
            ))

        round_level_cfg = context_engine_cfg.get("round_level_compressor_config", {})
        if isinstance(round_level_cfg, dict) and (round_level_cfg or auto_compression_cfg is not None):
            user_processors.append((
                "RoundLevelCompressor",
                {**round_level_cfg, "auto_compression": auto_compression_cfg}
                if auto_compression_cfg is not None else round_level_cfg,
            ))

        reasoning_loop_cfg = context_engine_cfg.get("reasoning_tool_loop_compact_config", {})
        if isinstance(reasoning_loop_cfg, dict) and reasoning_loop_cfg:
            reasoning_loop_cfg = {
                **reasoning_loop_cfg,
                "language": resolve_language(
                    str(config.get("preferred_language", "zh")).strip().lower()
                ),
            }
            user_processors.append(("ReasoningToolLoopCompactProcessor", reasoning_loop_cfg))

        context_rail = ContextProcessorRail(
            processors=user_processors if user_processors else None,
            preset=True,
            session_memory=session_memory_cfg,
            history_flush=flush_history_writes_async,
        )
        logger.info(
            "[JiuWenSwarmDeepAdapter] ContextProcessorRail create success for agent mode, "
            "user_processors=%s session_memory=%s",
            [p[0] for p in user_processors] if user_processors else "none",
            "enabled" if isinstance(session_memory_cfg, dict) else "disabled",
        )
        return context_rail
    except Exception as exc:
        logger.warning("[JiuWenSwarmDeepAdapter] ContextProcessorRail create failed: %s", exc)
        return None


async def ensure_persistent_checkpointer() -> None:
    """Ensure the process-wide default checkpointer uses sqlite persistence."""
    global _PERSISTENT_CHECKPOINTER_READY

    if _PERSISTENT_CHECKPOINTER_READY:
        return

    lock = await _get_persistent_checkpointer_lock()
    acquired = False
    try:
        try:
            await lock.acquire()
        except RuntimeError as acquire_exc:
            logger.exception(
                "[JiuWenSwarmDeepAdapter] _PERSISTENT_CHECKPOINTER_LOCK acquire failed: %s "
                "(lock repr=%r, running_loop=%r)",
                acquire_exc,
                lock,
                asyncio.get_event_loop(),
            )
            raise
        acquired = True
        if _PERSISTENT_CHECKPOINTER_READY:
            return

        try:
            PersistenceCheckpointerProvider()
            checkpoint_path = get_checkpoint_dir()
            checkpointer = await CheckpointerFactory.create(
                CheckpointerConfig(
                    type="persistence",
                    conf={"db_type": "sqlite", "db_path": f"{checkpoint_path}/checkpoint"},
                ),
            )
            CheckpointerFactory.set_default_checkpointer(checkpointer)
            _PERSISTENT_CHECKPOINTER_READY = True
            logger.info(
                "[JiuWenSwarmDeepAdapter] persistent checkpointer ready: %s",
                checkpoint_path / "checkpoint",
            )
        except Exception as exc:
            logger.error(
                "[JiuWenSwarmDeepAdapter] fail to setup checkpoint due to: %s",
                exc,
            )
            raise RuntimeError("persistent checkpointer initialization failed") from exc
    finally:
        if acquired:
            lock.release()


def _try_add_cache_control(msg: Any) -> None:
    """Add cache_control to the last content block of a message.

    Only modifies dict-based content blocks (safe for openjiuwen message types
    where content is ``Union[str, List[Union[str, dict]]]``). If the last block
    is a dict, we add ``cache_control: {"type": "ephemeral"}`` to it.

    Mark the last pre-prompt message for prompt caching, 
    while the btw/recap prompt itself carries no marker
    (skipCacheWrite — the side response doesn't create a new cache entry).

    String content is left untouched — converting it to a list would change
    the wire format and break the byte-identical prefix needed for cache hits.
    """
    content = getattr(msg, "content", None)
    if content is None:
        return
    if isinstance(content, list) and len(content) > 0:
        last_block = content[-1]
        if isinstance(last_block, dict):
            last_block["cache_control"] = {"type": "ephemeral"}


class _RuntimeCronToolContext:
    """Stable cron tool context proxy backed by per-task contextvars."""

    def __init__(self, tool_scope: str) -> None:
        self._tool_scope = tool_scope
        self._fallback_channel_id = CronTargetChannel.WEB.value
        self._fallback_session_id: str | None = None
        self._fallback_metadata: dict[str, Any] | None = None
        self._fallback_mode: str | None = None

    def remember_current_binding(self) -> None:
        self._fallback_channel_id = _CRON_TOOL_CHANNEL_ID.get()
        self._fallback_session_id = _CRON_TOOL_SESSION_ID.get()
        metadata = _CRON_TOOL_METADATA.get()
        self._fallback_metadata = dict(metadata) if isinstance(metadata, dict) else None
        self._fallback_mode = _CRON_TOOL_MODE.get()

    @property
    def channel_id(self) -> str:
        if _CRON_TOOL_BOUND.get():
            return _CRON_TOOL_CHANNEL_ID.get()
        return self._fallback_channel_id

    @property
    def session_id(self) -> str | None:
        if _CRON_TOOL_BOUND.get():
            return _CRON_TOOL_SESSION_ID.get()
        return self._fallback_session_id

    @property
    def metadata(self) -> dict[str, Any] | None:
        if _CRON_TOOL_BOUND.get():
            metadata = _CRON_TOOL_METADATA.get()
            if isinstance(metadata, dict):
                return metadata
        return self._fallback_metadata

    @property
    def mode(self) -> str | None:
        if _CRON_TOOL_BOUND.get():
            return _CRON_TOOL_MODE.get()
        return self._fallback_mode

    @property
    def tool_scope(self) -> str:
        return self._tool_scope


class JiuWenSwarmDeepAdapter(ExpertCapabilityMixin):
    SESSION_ADAPTER_IDLE_TTL_SEC = 24 * 60 * 60
    SESSION_ADAPTER_EVICT_BATCH_SIZE = 3
    SESSION_ADAPTER_RELOAD_RETRY_INTERVAL_SEC = 30.0
    _RUNTIME_STATE_WRITE_LIMIT = threading.BoundedSemaphore(2)

    """Deep SDK 适配器，实现 AgentAdapter 协议.

    封装所有 Deep SDK 专属逻辑：
    - DeepAgent 实例生命周期管理
    - Deep runtime tools 注册
    - Deep stream event 解析
    - Deep evolution 绑定
    - Deep interrupt / user_answer 处理
    """

    def __init__(self) -> None:
        # Apply the MCP per-call timeout patch once per process: wraps
        # StreamableHttpClient/SseClient.call_tool & list_tools in
        # asyncio.wait_for and honors config ``timeout_s`` (--timeout_s), so a
        # killed remote MCP server fails fast instead of hanging on the MCP
        # SDK's 300s SSE read timeout. Idempotent (module-level _PATCHED guard).
        apply_mcp_call_timeout_patch()
        # Fail-soft patch for openjiuwen's DeepAgent._register_pending_mcps:
        # stock behavior raises on the first failing MCP server, which sinks
        # the whole team round when a team member's spec.mcps is broken.
        # Idempotent (module-level _PATCHED guard).
        apply_mcp_register_failsoft_patch()
        self._instance: DeepAgent | None = None
        self._project_dir: str | None = None
        self._workspace_dir: str = str(get_agent_workspace_dir())
        self._agent_name: str = "main_agent"
        # 是否是 code-agent 形态. 基类 (deep adapter) 默认 False, 由子类
        # JiuwenSwarmCodeAdapter 在 __init__ 里改成 True. 该字段透传给
        # sysop_builder 的 ``build_filesystem_policy`` / ``create_sandbox_
        # sysop_card``, 决定沙箱挂的"主写入根"是用户工程目录 (project_dir,
        # code-agent 场景) 还是 agent 自己的 workspace 目录 (deep agent
        # 场景). 单点 source-of-truth, 避免分布在多个方法里靠 isinstance
        # 或字符串嗅探 agent_name 反推。
        self._is_code_agent: bool = False
        self._vision_tools_registered: bool = False
        self._audio_tools_registered: bool = False
        self._video_tool_registered: bool = False
        self._image_gen_tool_registered: bool = False
        self._model: Model | None = None
        self._model_client_config: ModelClientConfig | None = None
        self._model_request_config: ModelRequestConfig | None = None
        self._config_base_cache: dict[str, Any] | None = None
        self._config_cache: dict[str, Any] = {}
        self._filesystem_rail: SysOperationRail | None = None
        self._skill_rail: SkillUseRail | None = None
        self._stream_event_rail: JiuSwarmStreamEventRail | None = None
        self._openclaw_history_rail: OpenClawHistoryRail | None = None
        # Rewind-rebuilt session objects handed to the next stream invoke so its
        # create_context loads the rebuilt history instead of the stale
        # checkpointer state left by the aborted prior invoke. Core Session.pre_run
        # short-circuits on _pre_run_done, so a pre-populated session is not
        # reloaded by Runner._prepare_agent (rewind persist via a throwaway session
        # is not visible to the freshly-created invoke session — same root cause as
        # the cancel-context-loss bug).
        self._rewind_session: dict[str, Any] = {}
        # Track session IDs currently executing on this adapter instance.
        # Used by process_interrupt to avoid aborting sessions that are not
        # the target of the interrupt request (cross-session contamination).
        # Counter (not set) so concurrent tasks with the same session_id
        # (e.g., supplement while previous task still winding down) don't
        # prematurely remove the entry when the first task finishes.
        self._active_session_ids: Counter[str] = Counter()
        # Provenance of assistant text currently forwarded on the shared
        # interaction stream. A late user-round chat.final must not be demoted
        # just because a goal round already became active.
        self._stream_content_run_kind: str | None = None
        # In-flight asyncio tasks per session (stream/non-stream agent runs).
        self._session_agent_tasks: dict[str, set[asyncio.Task[Any]]] = {}
        self._task_planning_rail: TaskPlanningRail | None = None
        self._todo_progress_rail: TodoProgressRail | None = None
        self._context_assemble_rail: ContextAssembleRail | None = None
        self._context_assemble_mode: str | None = None
        self._context_processor_rail: ContextProcessorRail | None = None
        self._runtime_prompt_rail: RuntimePromptRail | None = None
        self._identity_rail: IdentityRail | None = None
        self._response_prompt_rail: ResponsePromptRail | None = None
        self._invocation_context_rail: InvocationContextRail | None = None
        self._security_rail: SecurityRail | None = None
        self._memory_rail: MemoryRail | None = None
        self._external_memory_rail: Any = None
        self._external_memory_rail_registered: bool = False
        self._external_memory_provider: str = ""
        # 记忆 embedding 配置指纹：用于检测 embed 段变化并据此重建 MemoryRail。
        # 重建 rail 才能让 _embedding_config 刷新；否则换 endpoint 时 rail 复用旧配置。
        self._memory_embedding_fingerprint: str = ""
        # 最近一次请求使用的 mode：reload 时无 runtime_config 上下文，靠它主动刷新 memory rail。
        self._last_mode: str | None = None
        # 延时重索引任务（debounce）：连续改多次 embedding 只在最后一次后跑一次。
        self._memory_reindex_task: asyncio.Task | None = None
        self._llm_retry_rail: LLMRetryRail | None = None
        self._model_response_guard_rail: ModelResponseGuardRail | None = None
        self._heartbeat_rail: HeartbeatRail | None = None
        self._skill_evolution_rail: SkillEvolutionRail | None = None
        self._evolution_interrupt_rail: EvolutionInterruptRail | None = None
        self._skill_create_rail: SkillCreateRail | None = None
        self._subagent_rail: SubagentRail | None = None
        self._ask_user_rail: StructuredAskUserRail | None = None
        self._tool_visibility_rail: XiaoyiDefaultToolVisibilityRail | None = None
        self._permission_rail: Any = None
        # xiaoyi 端侧版本/设备类型（gateway 随 metadata.xiaoyi_app_ver /
        # xiaoyi_device_type 透传，会话内稳定）：AskUser 结构化选项卡/交互
        # 能力的按请求开关依据，达到门限（手机端
        # ASK_USER_TABS_MIN_APP_VER / 手表端 smartWatch 独立版本线
        # ASK_USER_TABS_MIN_WATCH_APP_VER）才开启（见
        # _xiaoyi_interaction_supported）。
        self._client_app_ver: str = ""
        self._client_device_type: str = ""
        self._avatar_rail: Any = None
        self._memory_forbidden_rail: Any = None
        self._tool_cards = None
        self._evolution_watcher_tasks: set[asyncio.Task] = set()
        self._sys_operation = None
        self._sys_operation_card: SysOperationCard | None = None
        # Ids of the sys operations this adapter currently holds a reference on,
        # in acquisition order. ``cleanup`` releases them so a disposed adapter
        # stops pinning its SysOperation (and the ~16 tools derived from it) in
        # the process-global resource manager.
        self._retained_sys_operation_ids: list[str] = []
        self._vision_model_config: VisionModelConfig | None = None
        self._audio_model_config: AudioModelConfig | None = None
        self._video_model_config: bool = False
        self._image_gen_model_config: bool = False
        self._vision_tools: list[Any] = []
        self._audio_tools: list[Any] = []
        self._instance_overrides: dict[str, Any] = {}
        self._is_session_scoped_adapter: bool = False
        self._synced_history_tail_request_id: str | None = None
        # 被用户停止（interrupt(cancel) 命中）且未获回复的轮数：这些轮次会在
        # 会话历史留下悬空用户消息，下一次普通 chat.send 派发时消费计数并
        # 注入 <system-reminder> 提示（_consume_stopped_rounds_reminder）。
        self._stopped_unanswered_rounds: int = 0
        # Office (work) profile always uses English for system-prompt scaffolding
        # (identity / safety / skills / task_execution / runtime / env sections),
        # mirroring code mode. ``_runtime_language_override`` stays ``None`` in
        # the main ``create_instance`` path so ``_resolve_runtime_language``
        # returns ``"en"`` — this keeps ``system_prompt_builder.language`` (set
        # via ``_update_prompt_for_mode``) English, which drives the SAFETY /
        # skills / memory / subagent rails' en/cn branch selection. Only
        # ``configure_team_member_agent`` overrides this per team member.
        # Model-facing tool cards use ``_resolve_prompt_language``. User-visible
        # rails (CircuitBreakerRail / WorkAgentModeRail) and the response
        # Language section continue to read ``_resolve_output_language``.
        self._runtime_language_override: str | None = None
        self._force_english_runtime_prompt: bool = True
        # The configured string is only a bootstrap value for agent-core.  Its
        # final builder receives the individual static sections after startup.
        self._static_prompt_profile: str = "work"
        self._parent_session_id: str | None = None
        # Root-adapter-only: its own DeepAgent is built on demand (see
        # ``ensure_instance``), so the chat path does not pay for an instance it
        # never runs on.
        self._root_instance_requested: bool = False
        self._root_instance_lock: asyncio.Lock | None = None
        self._session_adapters: dict[str, JiuWenSwarmDeepAdapter] = {}
        self._session_adapter_locks: dict[str, asyncio.Lock] = {}
        self._session_adapter_last_used: dict[str, float] = {}
        self._session_adapter_config_version: int = 0
        self._session_adapter_versions: dict[str, int] = {}
        self._session_adapter_reload_failures: dict[str, tuple[int, float]] = {}
        self._pending_session_reload_config_base: dict[str, Any] | None = None
        self._pending_session_reload_env_overrides: dict[str, Any] | None = None
        self._session_instance_config: dict[str, Any] | None = None
        self._session_instance_mode: str = "agent"
        self._session_instance_sub_mode: str | None = None
        self._xiaoyi_phone_tools_registered: bool = False
        self._invoke_tool_registered: bool = False
        self._paid_search_registered: bool = False
        self._paid_search_tool: WebPaidSearchTool | None = None
        self._symphony_tools: list[Any] = []
        self._symphony_tools_registered: bool = False
        self._dynamic_experts_enabled: bool = False
        self._dynamic_expert_rounds: dict[str, Any] = {}
        self._symphony_orchestration_rail = None
        self._skill_retrieval_tools_registered: bool = False
        self._skill_retrieval_tools: list[Any] = []
        self._skill_retrieval_prompt_rail: SkillRetrievalPromptRail | None = None
        self._skill_manager: SkillManager | None = None
        self._a2x_client: Any | None = None
        self._a2x_config: dict[str, Any] = {}
        self._a2x_blank_service_id: str = ""
        self._a2x_blank_dataset: str = ""
        self._cron_runtime = CronRuntimeBridge()
        self._runtime_cron_tool_context = _RuntimeCronToolContext(
            tool_scope=f"runtime_{id(self):x}",
        )
        # Language the currently registered cron tools were built for, or None
        # when they are not registered yet. Doubles as the rebuild condition.
        self._cron_tools_registered_language: str | None = None
        # Git snapshot per (project dir, session), taken on a conversation's
        # first turn. Held on the adapter rather than module-globally so it is
        # reclaimed with the session instead of accumulating for the life of
        # the process.
        self._session_git_snapshots: dict[str, _GitSnapshot] = {}
        self._is_proactive_memory: bool | None = None
        self._model_cache: dict[str, Model] = {}
        self._model_name_to_keys: dict[str, list[str]] = {}
        # Cache system prompt to avoid re-building on every btw/recap call.
        # The system prompt is derived from project context (CLAUDE.md, skills, etc.)
        # which doesn't change within a session, so caching is safe.
        self._last_system_prompt: str = ""
        self._default_model_name: str = ""
        self._last_reload_model_fingerprint: str | None = None
        self._last_reload_system_prompt_fingerprint: str | None = None
        self._last_models_config_fingerprint: str | None = None
        self._registered_mcp_server_ids: set[str] = set()
        self._registered_mcp_servers: dict[str, McpServerConfig] = {}
        self._auto_harness_service: Optional[AutoHarnessService] = None
        self._dreaming_started = False
        self._dreaming_mode: str = "agent"
        self._send_file_toolkit: SendFileToolkit | None = None
        self._runtime_state_write_task: asyncio.Task[None] | None = None
        self._housekeeping_tasks: set[asyncio.Task[None]] = set()
        self._send_html_card_toolkit: SendHtmlCardToolkit | None = None
        self._append_reference_toolkit: XiaoyiAppendReferenceToolkit | None = None

    def _schedule_runtime_state_write(
        self,
        *,
        mode: str,
        language: str,
        channel: str,
        session_id: str | None,
        project_dir: str | None,
    ) -> None:
        """Persist diagnostic Git/runtime state without delaying chat handling."""
        # Some lightweight adapters are restored or constructed without the
        # full initializer (including focused rail tests). Treat the missing
        # diagnostic-task slot as idle; runtime-state persistence must never
        # break request configuration.
        current = getattr(self, "_runtime_state_write_task", None)
        if current is not None and not current.done():
            return

        async def _write() -> None:
            def _write_bounded() -> None:
                with self._RUNTIME_STATE_WRITE_LIMIT:
                    self._write_runtime_state(
                        mode=mode,
                        language=language,
                        channel=channel,
                        session_id=session_id,
                        project_dir=project_dir,
                    )

            await asyncio.to_thread(_write_bounded)

        task = asyncio.create_task(
            _write(),
            name=f"runtime-state-{session_id or 'default'}",
        )
        self._runtime_state_write_task = task

        def _clear(done: asyncio.Task[None]) -> None:
            if self._runtime_state_write_task is done:
                self._runtime_state_write_task = None
            try:
                done.result()
            except asyncio.CancelledError:
                pass
            except Exception:
                logger.debug(
                    "[JiuWenSwarmDeepAdapter] async runtime_state write failed",
                    exc_info=True,
                )

        task.add_done_callback(_clear)

    def set_skill_manager(self, skill_manager: SkillManager) -> None:
        """Inject shared SkillManager from facade for tool reuse."""
        self._skill_manager = skill_manager
        for adapter in getattr(self, "_session_adapters", {}).values():
            adapter.set_skill_manager(skill_manager)

    @staticmethod
    def _session_adapter_key(session_id: str | None) -> str:
        sid = str(session_id or "").strip()
        return sid or "default"

    def _new_session_scoped_adapter(self, session_id: str) -> "JiuWenSwarmDeepAdapter":
        """Create a child adapter that owns one DeepAgent for a single session."""
        adapter = type(self)()
        adapter.mark_as_session_scoped(session_id)
        if self._skill_manager is not None:
            adapter.set_skill_manager(self._skill_manager)
        return adapter

    def mark_as_session_scoped(self, session_id: str) -> None:
        self._is_session_scoped_adapter = True
        self._parent_session_id = session_id
        self._synced_history_tail_request_id = None
        self._history_sync_lagged = False

    def _mark_history_tail_synced(self, request_id: str | None) -> None:
        rid = str(request_id or "").strip()
        if not rid:
            return
        if getattr(self, "_history_sync_lagged", False):
            # 起跑前指纹落后于磁盘尾（warmup 命中旧快照且当轮 refresh 没补上/
            # refresh 失败）：本轮是在旧上下文上跑的，推进指纹会把未同步的
            # 历史段（典型：团队期记录）永久跳过——保持旧指纹，下轮 refresh
            # 继续补。标记由 _get_or_create_session_adapter 每轮起跑时重估。
            logger.info(
                "[JiuWenSwarmDeepAdapter] 指纹落后，轮末不推进: session=%s rid=%s synced=%s",
                getattr(self, "_parent_session_id", None),
                rid,
                self._synced_history_tail_request_id,
            )
            return
        self._synced_history_tail_request_id = rid

    def _get_cached_session_adapter(self, session_id: str | None) -> "JiuWenSwarmDeepAdapter | None":
        sid = self._session_adapter_key(session_id)
        return self._session_adapters.get(sid)

    def has_session_runtime(self, session_id: str | None) -> bool:
        """Whether this adapter owns the session-scoped runtime for *session_id*.

        Only meaningful on a root (non-session-scoped) adapter: it exposes the
        live ``_session_adapters`` registry so callers (AgentManager session
        reverse-lookup for interrupt/cancel routing) can find the exact agent
        instance a chat.send turn ran on, instead of guessing by channel.
        """
        if self._is_session_scoped_adapter:
            return self._session_adapter_key(self._parent_session_id) == self._session_adapter_key(session_id)
        return self._get_cached_session_adapter(session_id) is not None

    def _iter_session_adapters_for_reload(
        self,
        target_session_id: str | None = None,
    ) -> list[tuple[str, "JiuWenSwarmDeepAdapter"]]:
        target_sid = str(target_session_id or "").strip()
        if not target_sid:
            return list(self._session_adapters.items())
        adapter = self._session_adapters.get(self._session_adapter_key(target_sid))
        if adapter is None:
            return []
        return [(self._session_adapter_key(target_sid), adapter)]

    def _touch_session_adapter(self, session_id: str | None) -> None:
        self._session_adapter_last_used[self._session_adapter_key(session_id)] = time.time()

    def _drop_session_adapter_cache_entry(
        self,
        session_id: str,
        *,
        remove_lock: bool = True,
        remove_runtime_state: bool = True,
    ) -> None:
        self._session_adapters.pop(session_id, None)
        if remove_lock:
            self._session_adapter_locks.pop(session_id, None)
        self._session_adapter_last_used.pop(session_id, None)
        self._session_adapter_versions.pop(session_id, None)
        self._session_adapter_reload_failures.pop(session_id, None)
        if not remove_runtime_state:
            return
        try:
            get_runtime_state_path(session_id).unlink(missing_ok=True)
        except Exception:
            logger.debug(
                "[JiuWenSwarmDeepAdapter] remove runtime_state failed: session_id=%s",
                session_id,
                exc_info=True,
            )

    def _mark_session_adapters_stale_for_reload(
        self,
        config_base: dict[str, Any],
        env_overrides: dict[str, Any] | None,
    ) -> None:
        self._session_adapter_config_version += 1
        self._pending_session_reload_config_base = copy.deepcopy(config_base)
        self._pending_session_reload_env_overrides = (
            copy.deepcopy(env_overrides) if isinstance(env_overrides, dict) else None
        )
        if self._session_adapters:
            logger.info(
                "[JiuWenSwarmDeepAdapter] marked %d session adapters stale for lazy reload "
                "(version=%d)",
                len(self._session_adapters),
                self._session_adapter_config_version,
            )

    async def _reload_session_adapter_if_stale(
        self,
        session_id: str,
        adapter: "JiuWenSwarmDeepAdapter",
    ) -> None:
        current_version = self._session_adapter_config_version
        if self._session_adapter_versions.get(session_id, 0) >= current_version:
            return
        config_base = self._pending_session_reload_config_base
        if not isinstance(config_base, dict):
            self._session_adapter_versions[session_id] = current_version
            self._session_adapter_reload_failures.pop(session_id, None)
            return
        failed = self._session_adapter_reload_failures.get(session_id)
        if failed is not None:
            failed_version, failed_at = failed
            if (
                failed_version == current_version
                and time.monotonic() - failed_at < self.SESSION_ADAPTER_RELOAD_RETRY_INTERVAL_SEC
            ):
                logger.debug(
                    "[JiuWenSwarmDeepAdapter] lazy session adapter reload retry suppressed: "
                    "session_id=%s version=%s",
                    session_id,
                    current_version,
                )
                return
        try:
            from jiuwenswarm.common.stall_watchdog import stall_watchdog

            async with stall_watchdog(f"reload_session_adapter sid={session_id}"):
                await adapter.reload_agent_config(
                    config_base,
                    self._pending_session_reload_env_overrides,
                    target_session_id=session_id,
                )
        except Exception as exc:
            logger.warning(
                "[JiuWenSwarmDeepAdapter] lazy session adapter reload failed: session_id=%s error=%s",
                session_id,
                exc,
            )
            self._session_adapter_reload_failures[session_id] = (
                current_version,
                time.monotonic(),
            )
            return
        self._session_adapter_versions[session_id] = current_version
        self._session_adapter_reload_failures.pop(session_id, None)

    async def _evict_idle_session_adapters(self) -> None:
        if self._is_session_scoped_adapter:
            return

        now = time.time()
        evicted = 0
        for sid in list(self._session_adapters):
            if evicted >= self.SESSION_ADAPTER_EVICT_BATCH_SIZE:
                break
            last_used = self._session_adapter_last_used.get(sid, 0.0)
            if now - last_used < self.SESSION_ADAPTER_IDLE_TTL_SEC:
                continue
            lock = self._session_adapter_locks.get(sid)
            if lock is not None and (
                lock.locked() or self._session_adapter_lock_has_waiters(lock)
            ):
                continue
            if await self.cleanup_session_adapter(sid):
                evicted += 1

    async def cleanup_session_adapter(self, session_id: str | None) -> bool:
        """Release an idle session-scoped adapter without deleting session history."""
        sid = self._session_adapter_key(session_id)
        if self._is_session_scoped_adapter:
            if self._session_adapter_key(self._parent_session_id) != sid:
                return False
            if self.is_session_active(sid) or self.is_deep_agent_executing_for_session(sid):
                return False
            await self.cleanup()
            return True

        lock = self._session_adapter_locks.get(sid)
        if lock is not None and (
            lock.locked() or self._session_adapter_lock_has_waiters(lock)
        ):
            async with lock:
                pass
            # A request that was creating/reloading this child may be about to mark it active.
            # If the preceding lock owner removed (or failed to create) the
            # child and no reconnect is queued, this waiter is responsible for
            # pruning the now-empty lock.  Without this, concurrent disconnect
            # cleanup calls leave an empty lock behind forever and
            # has_session_runtime() keeps reporting the session as retained.
            if (
                sid not in self._session_adapters
                and self._is_session_lock_idle(sid, lock)
            ):
                self._session_adapter_last_used.pop(sid, None)
                self._session_adapter_versions.pop(sid, None)
                self._session_adapter_reload_failures.pop(sid, None)
                self._session_adapter_locks.pop(sid, None)
            return False

        lock = self._session_adapter_locks.setdefault(sid, asyncio.Lock())
        cleaned = False
        remove_lock_after_release = False
        async with lock:
            adapter = self._session_adapters.get(sid)
            if adapter is None:
                self._session_adapter_last_used.pop(sid, None)
                self._session_adapter_versions.pop(sid, None)
                self._session_adapter_reload_failures.pop(sid, None)
                remove_lock_after_release = True
            else:
                if adapter.is_session_active(sid) or adapter.is_deep_agent_executing_for_session(sid):
                    return False
                try:
                    await adapter.cleanup()
                except Exception as exc:
                    logger.warning(
                        "[JiuWenSwarmDeepAdapter] session adapter cleanup failed: session_id=%s error=%s",
                        sid,
                        exc,
                    )
                    return False
                self._drop_session_adapter_cache_entry(sid, remove_lock=False)
                remove_lock_after_release = True
                cleaned = True
        if remove_lock_after_release and self._is_session_lock_idle(sid, lock):
            self._session_adapter_locks.pop(sid, None)
        if cleaned:
            logger.info("[JiuWenSwarmDeepAdapter] session scoped DeepAgent removed: session_id=%s", sid)
        return cleaned

    def _is_session_lock_idle(self, sid: str, lock: asyncio.Lock) -> bool:
        """Check whether the session lock is the current one and has no active holders or waiters."""
        return (
            self._session_adapter_locks.get(sid) is lock
            and not lock.locked()
            and not self._session_adapter_lock_has_waiters(lock)
        )

    @staticmethod
    def _session_adapter_lock_has_waiters(lock: asyncio.Lock) -> bool:
        # asyncio.Lock has no public waiter inspection; keep the lock if a reconnect is queued on it.
        waiters = getattr(lock, "_waiters", None)
        return any(not waiter.cancelled() for waiter in list(waiters or ()))

    async def _get_or_create_session_adapter(
        self,
        session_id: str | None,
        *,
        warmup_exclude_request_id: str | None = None,
    ) -> "JiuWenSwarmDeepAdapter":
        """Return the session-owned adapter, creating and initializing it once."""
        from jiuwenswarm.server.request_context import await_request_cleanup, raise_if_request_cancelled

        raise_if_request_cancelled()
        if self._is_session_scoped_adapter:
            self._touch_session_adapter(session_id)
            return self

        sid = self._session_adapter_key(session_id)
        lock = self._session_adapter_locks.setdefault(sid, asyncio.Lock())
        async with lock:
            existing = self._session_adapters.get(sid)
            if existing is not None:
                await self._reload_session_adapter_if_stale(sid, existing)
                raise_if_request_cancelled()
                # 预热实例的 create 期专家重放早于 metadata 写入（空放）；
                # 复用前对账补挂（一次性、幂等，详见 expert_capability）。
                reconcile = getattr(existing, "_reconcile_expert_binding_on_reuse", None)
                if callable(reconcile):
                    await reconcile()
                try:
                    from jiuwenswarm.agents.harness.common.session_ops_service import (
                        refresh_session_context_if_stale,
                    )

                    # refresh 的历史/上下文按键 = 运行实例的真实会话 id
                    # （DeepAgent._interaction_session），不是渠道会话键——
                    # 用渠道键读历史会拿到陈旧/错位文件，重建出残缺上下文
                    # （2026-11-07 a.py 轮：续跑输出深圳天气复述且不执行删除）。
                    _agent_sid = sid
                    try:
                        _interaction = getattr(
                            getattr(existing, "_instance", None),
                            "_interaction_session",
                            None,
                        )
                        _get_sid = getattr(_interaction, "get_session_id", None)
                        if callable(_get_sid):
                            _agent_sid = str(_get_sid()) or sid
                    except Exception:
                        pass
                    existing._synced_history_tail_request_id = (
                        await refresh_session_context_if_stale(
                            deep_agent=getattr(existing, "_instance", None),
                            session_id=_agent_sid,
                            exclude_request_id=warmup_exclude_request_id,
                            synced_tail_request_id=getattr(
                                existing, "_synced_history_tail_request_id", None
                            ),
                        )
                    )
                    existing._history_sync_lagged = _history_tail_lagged(
                        existing._synced_history_tail_request_id,
                        sid,
                        warmup_exclude_request_id,
                    )
                except Exception as exc:
                    logger.warning(
                        "[JiuWenSwarmDeepAdapter] session context refresh failed: "
                        "session_id=%s error=%s",
                        sid,
                        exc,
                    )
                raise_if_request_cancelled()
                self._touch_session_adapter(sid)
                return existing

            adapter = self._new_session_scoped_adapter(sid)
            config = (
                dict(self._session_instance_config)
                if isinstance(self._session_instance_config, dict)
                else None
            )
            try:
                create_started_at = time.monotonic()
                from jiuwenswarm.common.stall_watchdog import stall_watchdog

                async with stall_watchdog(f"create_instance sid={sid}"):
                    await adapter.create_instance(
                        config,
                        mode=self._session_instance_mode,
                        sub_mode=self._session_instance_sub_mode,
                    )
                raise_if_request_cancelled()
                instance_ready_at = time.monotonic()

                async with stall_watchdog(f"start_interaction sid={sid}", first_after_seconds=15.0):
                    await adapter.start_interaction(session_id=sid)
                raise_if_request_cancelled()
                interaction_ready_at = time.monotonic()

                # A brand-new session adapter is created from ``_session_instance_config``
                # (which may predate the latest global reload). If a global reload left a
                # pending ``config_base``, apply it now so the new session reflects the
                # same configuration as already-existing sessions that reload lazily.
                # ``_reload_session_adapter_if_stale`` owns the version bookkeeping
                # (including the no-pending case, where it silently catches up).
                await self._reload_session_adapter_if_stale(sid, adapter)
                # 服务重启 / adapter 被驱逐后重建时，context_engine 内存池为空，
                # 而 chat.send 主路径不会回灌磁盘 history.jsonl——继续历史会话时
                # 模型将拿到空上下文。这里在新建 adapter 后从磁盘恢复上下文
                # （全新会话磁盘无历史，warmup 内部会静默跳过）。
                try:
                    from jiuwenswarm.agents.harness.common.session_ops_service import (
                        refresh_session_context_if_stale,
                        warmup_session_context,
                    )

                    # warmup 返回本次恢复实际覆盖到的 history 尾：快照恢复时是
                    # 快照尾指纹（可能早于磁盘尾，如团队期不经默认 agent、快照
                    # 停在装团前）。落后时立刻补一轮增量同步，让本轮就带上快照后
                    # 的历史——否则本轮失忆，且轮末指纹无条件推进会把这段缺口
                    # 永久跳过（后续 refresh 指纹相等静默不补）。
                    adapter._synced_history_tail_request_id = await warmup_session_context(
                        deep_agent=getattr(adapter, "_instance", None),
                        session_id=sid,
                        exclude_request_id=warmup_exclude_request_id,
                    )
                    _agent_sid = sid
                    try:
                        _interaction = getattr(
                            getattr(adapter, "_instance", None),
                            "_interaction_session",
                            None,
                        )
                        _get_sid = getattr(_interaction, "get_session_id", None)
                        if callable(_get_sid):
                            _agent_sid = str(_get_sid()) or sid
                    except Exception:
                        pass
                    adapter._synced_history_tail_request_id = (
                        await refresh_session_context_if_stale(
                            deep_agent=getattr(adapter, "_instance", None),
                            session_id=_agent_sid,
                            exclude_request_id=warmup_exclude_request_id,
                            synced_tail_request_id=adapter._synced_history_tail_request_id,
                        )
                    )
                    adapter._history_sync_lagged = _history_tail_lagged(
                        adapter._synced_history_tail_request_id,
                        sid,
                        warmup_exclude_request_id,
                    )
                except Exception as exc:
                    logger.warning(
                        "[JiuWenSwarmDeepAdapter] session context warmup failed: "
                        "session_id=%s error=%s",
                        sid,
                        exc,
                    )
                self._touch_session_adapter(sid)
                # Cold-start cost of a session's first turn, split so a slow one can
                # be attributed to agent assembly vs. interaction startup.
                server_logger.info(
                    "[AgentServer] session adapter created: session_id=%s create_instance_ms=%.1f"
                    " start_interaction_ms=%.1f total_ms=%.1f",
                    sid,
                    (instance_ready_at - create_started_at) * 1000,
                    (interaction_ready_at - instance_ready_at) * 1000,
                    (time.monotonic() - create_started_at) * 1000,
                )
                raise_if_request_cancelled()
                self._session_adapters[sid] = adapter
                return adapter
            except BaseException:
                # This child has not been published. No other session owns it.
                # Discard its reload bookkeeping too, but keep the held lock and
                # persisted runtime state for the next initialization attempt.
                self._drop_session_adapter_cache_entry(sid, remove_lock=False, remove_runtime_state=False)
                try:
                    await await_request_cleanup(adapter.cleanup())
                except (Exception, asyncio.CancelledError):
                    logger.warning("[JiuWenSwarmDeepAdapter] incomplete session initialization cleanup failed: session=%s", sid, exc_info=True)
                raise

    @staticmethod
    def _get_a2x_config(config_base: dict[str, Any]) -> dict[str, Any]:
        """Resolve A2X config from ``react.a2x_registry`` with safe defaults."""
        return resolve_a2x_config(config_base)

    def _sync_a2x_runtime_state(self) -> None:
        """Expose A2X runtime state on the underlying DeepAgent instance."""
        if self._instance is None:
            return
        setattr(self._instance, "_jiuwen_a2x_client", self._a2x_client)
        setattr(self._instance, "_jiuwen_a2x_config", self._a2x_config)
        setattr(self._instance, "_jiuwen_a2x_blank_service_id", self._a2x_blank_service_id)
        setattr(self._instance, "_jiuwen_a2x_blank_dataset", self._a2x_blank_dataset)

    # -- _active_session_ids helpers (Counter-based, not set) --
    # Counter allows the same session_id to be registered by concurrent tasks
    # (e.g., supplement while previous task winds down). A set would collapse
    # duplicate adds and the first task's discard would evict the second.

    def _mark_session_active(self, session_id: str) -> None:
        """Increment the active-task count for *session_id*."""
        sid = self._resolve_interrupt_session_id(session_id)
        self._active_session_ids[sid] += 1

    def _unmark_session_active(self, session_id: str, *, cleanup_rail: bool = True) -> None:
        """Decrement the active-task count for *session_id*; remove when zero.

        When the count drops to zero, optionally cleans up per-session rail state.
        Skip ``cleanup_rail`` when the stream consumer was cancelled but AgentServer
        work may still be winding down — ``process_interrupt`` owns teardown then.
        """
        sid = self._resolve_interrupt_session_id(session_id)
        count = self._active_session_ids.get(sid, 0)
        if count <= 1:
            self._active_session_ids.pop(sid, None)
            if cleanup_rail and self._stream_event_rail is not None:
                try:
                    self._stream_event_rail.cleanup_session(sid)
                except Exception as exc:
                    logger.warning(
                        "[JiuWenSwarmDeepAdapter] cleanup_session(%s) failed: %s",
                        sid, exc,
                    )
            if cleanup_rail:
                circuit_breaker_rail = getattr(self, "_circuit_breaker_rail", None)
                if circuit_breaker_rail is not None:
                    try:
                        circuit_breaker_rail.cleanup_session(sid)
                    except Exception as exc:
                        logger.warning(
                            "[JiuWenSwarmDeepAdapter] circuit_breaker cleanup_session(%s) failed: %s",
                            sid, exc,
                        )
        else:
            self._active_session_ids[sid] = count - 1

    def _is_session_active(self, session_id: str) -> bool:
        """Return True if at least one task is running for *session_id*."""
        sid = self._resolve_interrupt_session_id(session_id)
        if self._active_session_ids.get(sid, 0) > 0:
            return True
        return self._session_has_registered_tasks(sid)

    def is_session_active(self, session_id: str) -> bool:
        return self._is_session_active(session_id)

    def has_session_runtime(self, session_id: str | None = None) -> bool:
        """Return whether this adapter still owns session runtime."""
        if session_id is not None:
            sid = self._session_adapter_key(session_id)
            if self._is_session_scoped_adapter:
                return self._session_adapter_key(self._parent_session_id) == sid
            return bool(
                sid in self._session_adapters
                or sid in self._session_adapter_locks
                or self._active_session_ids.get(sid, 0) > 0
                or sid in self._session_agent_tasks
            )
        if self._is_session_scoped_adapter:
            return True
        return bool(
            self._session_adapters
            or self._session_adapter_locks
            or self._active_session_ids
            or self._session_agent_tasks
        )

    def session_runtime_state(self, session_id: str | None = None) -> dict[str, bool]:
        """Per-container view behind :meth:`has_session_runtime` (for diagnostics)."""
        if self._is_session_scoped_adapter:
            return {
                "adapter.session_scoped": (
                    self._session_adapter_key(self._parent_session_id)
                    == self._session_adapter_key(session_id)
                )
            }
        sid = self._session_adapter_key(session_id) if session_id is not None else None
        if sid is None:
            return {
                "adapter.session_adapters": bool(self._session_adapters),
                "adapter.session_adapter_locks": bool(self._session_adapter_locks),
                "adapter.active_session_ids": bool(self._active_session_ids),
                "adapter.session_agent_tasks": bool(self._session_agent_tasks),
            }
        return {
            "adapter.session_adapters": sid in self._session_adapters,
            "adapter.session_adapter_locks": sid in self._session_adapter_locks,
            "adapter.active_session_ids": self._active_session_ids.get(sid, 0) > 0,
            "adapter.session_agent_tasks": sid in self._session_agent_tasks,
        }

    def _session_has_registered_tasks(self, session_id: str) -> bool:
        tasks = getattr(self, "_session_agent_tasks", {}).get(session_id)
        return bool(tasks and any(not task.done() for task in tasks))

    def _deep_agent_loop_session_id(self) -> str | None:
        instance = getattr(self, "_instance", None)
        if instance is None:
            return None
        loop_session = getattr(instance, "_loop_session", None)
        if loop_session is None:
            return None
        loop_sid = ""
        get_session_id = getattr(loop_session, "get_session_id", None)
        if callable(get_session_id):
            try:
                loop_sid = str(get_session_id() or "")
            except Exception:
                loop_sid = ""
        if not loop_sid:
            loop_sid = str(getattr(loop_session, "session_id", "") or "")
        # Return None when the loop session_id is unknown — callers use None
        # as a conservative signal ("assume DeepAgent is executing").
        # Normalizing "" → "default" would defeat that check and could cause
        # _other_active_sessions to undercount, triggering a premature global abort.
        if not loop_sid or loop_sid == "default":
            return None
        return self._resolve_interrupt_session_id(loop_sid)

    def _related_mismatch_enabled(self) -> bool:
        """Conservative relaxation switch for the problem-3 fix (default: on).

        ``execution_guard.stale_interrupt_clear.related_mismatch_enabled=false``
        restores the pre-fix behaviour (fresh-turn cleanup refuses whenever
        ``loop_sid != target_sid``), for emergency rollback without redeploy.
        """
        try:
            from jiuwenswarm.common.config import get_config

            guard_cfg = (get_config() or {}).get("execution_guard") or {}
            cfg = guard_cfg.get("stale_interrupt_clear") or {}
            return cfg.get("related_mismatch_enabled", True) is not False
        except Exception:
            return True

    async def _clear_pending_interaction_interrupt(
        self,
        session_id: str | None,
        *,
        require_pure_ask_user: bool = True,
        force: bool = False,
    ) -> bool:
        """Drop an abandoned interaction round without leaving open tool calls.

        ``force=True`` 时不再要求「上下文最后一条消息正好是被中断的 ai_message」：
        并行子代理场景下父会话的上下文尾部往往是其它子代理的 tool 结果，
        但残留的 ``interrupted_tools`` 仍会把后续每条普通消息都当成续跑输入
        （见 :meth:`_discard_stale_interrupt_for_fresh_turn`）。

        2026-11-09 保守放宽（问题 3）：``force=True``（新一轮兜底）时，若
        loop session 与目标会话**同树**（``_is_related_session``，如父 ``A`` ↔
        子 ``A_B``）且 loop session **不活跃**，允许跨会话清理残留中断态——
        修复暖池换绑/子代理父子场景下 ``loop_sid != target_sid`` 静默放弃兜底。
        防护三原则：
        - 活跃的相关会话一律拒绝（绝不误清子代理在跑的 ask_user/审批卡）；
        - 判活通过到 ``update_state`` 之间全程同步、无任何 await——单线程
          事件循环下原子生效，无需二次判活；
        - mismatch 路径只清 state，不碰任何一侧 context（缩小爆炸半径）。
        非 force 调用方（cancel/supplement）行为完全不变。
        """
        instance = getattr(self, "_instance", None)
        loop_session = getattr(instance, "_loop_session", None)
        loop_sid = self._deep_agent_loop_session_id()
        target_sid = self._resolve_interrupt_session_id(session_id)
        enabled = self._related_mismatch_enabled()
        related_shape = (
            loop_session is not None
            and loop_sid is not None
            and loop_sid != target_sid
            and self._is_related_session(target_sid, loop_sid)
        )
        related_mismatch = bool(force and related_shape and enabled)
        if loop_session is None or (loop_sid != target_sid and not related_mismatch):
            if force:
                # 区分「开关关闭」与「真无关」：应急处置时日志必须能分辨
                # 兜底放弃是策略使然还是拓扑无关。
                tag = (
                    "stale_interrupt.skipped.disabled"
                    if related_shape and not enabled
                    else "stale_interrupt.skipped.unrelated"
                )
                logger.warning(
                    "[JiuWenSwarmDeepAdapter] interrupt: cannot drop stale "
                    "interaction state, loop session mismatch loop_sid=%s "
                    "target_sid=%s (%s)",
                    loop_sid,
                    target_sid,
                    tag,
                )
            return False

        if related_mismatch and self._is_session_live(loop_sid):
            # 隐患防护：相关会话正在跑（如子代理的 ask_user/审批卡挂起中）
            # 时绝不能清——可清的残留只属于已结束的轮次。
            logger.warning(
                "[JiuWenSwarmDeepAdapter] interrupt: skip stale-interrupt "
                "clear, related loop session is LIVE loop_sid=%s "
                "target_sid=%s (stale_interrupt.skipped.live)",
                loop_sid,
                target_sid,
            )
            return False

        try:
            state = loop_session.get_state(INTERRUPTION_KEY)
            interrupted_tools = getattr(state, "interrupted_tools", None)
            if not isinstance(interrupted_tools, dict) or not interrupted_tools:
                return False
            if require_pure_ask_user and any(
                getattr(getattr(entry, "tool_call", None), "name", None) != "ask_user"
                for entry in interrupted_tools.values()
            ):
                return False

            ai_message = getattr(state, "ai_message", None)
            pending_calls = list(getattr(ai_message, "tool_calls", None) or [])
            if not pending_calls:
                return False
            if require_pure_ask_user and any(
                getattr(tool_call, "name", None) != "ask_user" for tool_call in pending_calls
            ):
                return False

            cleared_related = False
            if related_mismatch:
                # 原子性说明：自上方判活通过到此处 update_state 之间全部为
                # 同步代码、无任何 await，单线程事件循环下不可能有新轮次穿插
                # 置活——单次判活即原子，无需二次检查。
                loop_session.update_state({INTERRUPTION_KEY: None})
                # mismatch 路径只清 state：不 pop 任何一侧 context、
                # 不做跨会话 save_contexts，避免上下文混写损坏。
                await loop_session.commit()
                cleared_related = True
            else:
                react_agent = getattr(instance, "react_agent", None)
                context_engine = getattr(react_agent, "context_engine", None)
                context = (
                    context_engine.get_context(session_id=target_sid)
                    if context_engine is not None
                    else None
                )
                messages = list(context.get_messages() or []) if context is not None else []
                last_calls = list(getattr(messages[-1], "tool_calls", None) or []) if messages else []
                pending_signature = [
                    (getattr(tool_call, "id", None), getattr(tool_call, "name", None))
                    for tool_call in pending_calls
                ]
                last_signature = [
                    (getattr(tool_call, "id", None), getattr(tool_call, "name", None))
                    for tool_call in last_calls
                ]
                signature_matches = last_signature == pending_signature
                if not signature_matches and not force:
                    return False

                if signature_matches:
                    context.pop_messages(1, with_history=True)
                else:
                    # 尾部已经不是那条 ai_message：历史里留着未配对的 tool_call，
                    # 但它不影响后续轮的模型调用（同轮其它子代理已回结果），
                    # 比继续让旧中断吃掉用户输入安全得多。
                    logger.warning(
                        "[JiuWenSwarmDeepAdapter] interrupt: dropping stale "
                        "interaction state without context tail session=%s "
                        "pending=%s last=%s",
                        target_sid,
                        pending_signature,
                        last_signature,
                    )
                loop_session.update_state({INTERRUPTION_KEY: None})
                await context_engine.save_contexts(loop_session)
                # save_contexts() only copies the updated context into the session
                # state.  Persist the full session checkpoint as well, otherwise an
                # adapter eviction or process restart can reload the abandoned
                # ask_user interruption from storage.
                await loop_session.commit()

            if cleared_related:
                logger.info(
                    "[JiuWenSwarmDeepAdapter] interrupt: cleared stale interaction "
                    "state on related loop session loop_sid=%s target_sid=%s "
                    "tools=%s (stale_interrupt.cleared.related)",
                    loop_sid,
                    target_sid,
                    sorted(
                        str(getattr(getattr(entry, "tool_call", None), "name", "") or "")
                        for entry in (interrupted_tools or {}).values()
                    ),
                )
            else:
                logger.info(
                    "[JiuWenSwarmDeepAdapter] interrupt: cleared pending "
                    "interaction state session=%s",
                    target_sid,
                )
            return True
        except Exception:
            logger.warning(
                "[JiuWenSwarmDeepAdapter] interrupt: failed to inspect "
                "pending interaction state session=%s",
                target_sid,
                exc_info=True,
            )
            return False

    def _is_deep_agent_executing_for_session(self, session_id: str) -> bool:
        """True when the shared DeepAgent still runs stream/task-loop work for *session_id*."""
        instance = getattr(self, "_instance", None)
        if instance is None or not getattr(instance, "_invoke_active", False):
            return False
        stream_task = getattr(instance, "_stream_process_task", None)
        if stream_task is not None and not stream_task.done():
            loop_sid = self._deep_agent_loop_session_id()
            if loop_sid is None:
                return True
            return self._is_related_session(session_id, loop_sid)
        return False

    def is_deep_agent_executing_for_session(self, session_id: str) -> bool:
        return self._is_deep_agent_executing_for_session(session_id)

    def _is_session_live(self, session_id: str) -> bool:
        sid = self._resolve_interrupt_session_id(session_id)
        return (
            self._is_session_active(sid)
            or self._is_deep_agent_executing_for_session(sid)
        )

    @staticmethod
    def _is_related_session(target_sid: str, other_sid: str) -> bool:
        """Return True when *other_sid* belongs to the same session tree as *target_sid*.

        Covers direct ancestor/descendant relationships only
        (e.g. ``A`` ↔ ``A_B``, ``A`` ↔ ``A_B_C``).  Siblings such as
        ``tui_a`` and ``tui_b`` are treated as unrelated — they are
        independent root sessions that share a channel-prefix convention,
        not sub-sessions of a common parent.
        """
        if not target_sid or not other_sid:
            return target_sid == other_sid
        if other_sid == target_sid:
            return True
        return other_sid.startswith(f"{target_sid}_") or target_sid.startswith(f"{other_sid}_")

    def _other_active_sessions(self, session_id: str) -> int:
        """Return live tasks for sessions unrelated to *session_id*."""
        normalized = self._resolve_interrupt_session_id(session_id)
        candidate_sids = set(self._active_session_ids.keys())
        candidate_sids.update(getattr(self, "_session_agent_tasks", {}).keys())
        loop_sid = self._deep_agent_loop_session_id()
        if loop_sid is not None:
            candidate_sids.add(loop_sid)
        total = 0
        for sid in candidate_sids:
            if self._is_related_session(normalized, sid):
                continue
            if self._is_session_live(sid):
                total += max(self._active_session_ids.get(sid, 0), 1)
        return total

    async def _halt_deep_agent_execution(self, reason: str) -> None:
        """Cooperatively abort DeepAgent and cancel in-flight scheduler tasks."""
        if self._instance is None:
            return
        # Cancel scheduler tasks FIRST so in-flight LLM HTTP requests raise
        # CancelledError promptly.  This allows the _stream_process background
        # task (which instance.abort() waits on via _cancel_stream_process_task)
        # to unwind quickly instead of blocking until the LLM call times out.
        #
        # Placed before instance.abort() to break the circular wait:
        #   instance.abort() → await _stream_process_task
        #   → _stream_process_task stuck in LLM request
        #   → LLM request cancelled by _cancel_scheduler_running_tasks()
        #   → but _cancel_scheduler_running_tasks() was AFTER abort() → deadlock.
        self._cancel_scheduler_running_tasks()
        try:
            try:
                # asyncio.shield protects abort() from re-injected CancelledError
                # when called from a CancelledError handler — a second task.cancel()
                # would otherwise interrupt abort() mid-execution, leaving the
                # DeepAgent in a partially-aborted state.  shield() ensures abort()
                # runs to completion even if the outer task is re-cancelled.
                await asyncio.shield(self._instance.abort())
                logger.info(
                    "[JiuWenSwarmDeepAdapter] interrupt(%s): 已终止 DeepAgent 任务循环",
                    reason,
                )
            except asyncio.CancelledError:
                # shield() absorbed the re-cancellation; abort() completed.
                logger.info(
                    "[JiuWenSwarmDeepAdapter] interrupt(%s): instance.abort 在 shield 下完成"
                    "（外层 task 被二次 cancel）",
                    reason,
                )
            except Exception as exc:
                logger.warning(
                    "[JiuWenSwarmDeepAdapter] interrupt(%s): instance.abort 失败: %s",
                    reason,
                    exc,
                )
        finally:
            # Safety net: cancel again in case new scheduler tasks were spawned
            # between the first cancel and abort().
            self._cancel_scheduler_running_tasks()

    def _register_session_agent_task(self, session_id: str) -> None:
        task = asyncio.current_task()
        if task is None:
            return
        sid = self._resolve_interrupt_session_id(session_id)
        self._session_agent_tasks.setdefault(sid, set()).add(task)

    def _unregister_session_agent_task(self, session_id: str) -> None:
        task = asyncio.current_task()
        if task is None:
            return
        sid = self._resolve_interrupt_session_id(session_id)
        bucket = self._session_agent_tasks.get(sid)
        if bucket is None:
            return
        bucket.discard(task)
        if not bucket:
            self._session_agent_tasks.pop(sid, None)

    async def _cancel_session_agent_tasks(self, session_id: str) -> int:
        sid = self._resolve_interrupt_session_id(session_id)
        tasks_dict = getattr(self, "_session_agent_tasks", None)
        if not tasks_dict:
            return 0
        tasks = list(tasks_dict.pop(sid, set()))
        cancelled = 0
        for task in tasks:
            if task is not None and not task.done():
                task.cancel()
                cancelled += 1
        if cancelled:
            logger.info(
                "[JiuWenSwarmDeepAdapter] interrupt: cancelled %d agent asyncio task(s) session=%s",
                cancelled,
                sid,
            )
            # 等待被取消的任务完成清理，避免僵尸调用：
            # task.cancel() 只调度 CancelledError，不保证任务已停止。
            # 如果不等待，后续 interrupt 处理（rail.abort, instance.abort）
            # 可能与任务清理并发执行，且调用方可能在任务仍在运行时返回"成功"。
            await asyncio.gather(*[t for t in tasks if t is not None], return_exceptions=True)
        return cancelled

    def _clear_a2x_runtime_state(self) -> None:
        """Remove exposed A2X runtime state from the underlying DeepAgent instance."""
        if self._instance is None:
            return
        for attr, value in (
            ("_jiuwen_a2x_client", None),
            ("_jiuwen_a2x_config", {}),
            ("_jiuwen_a2x_blank_service_id", ""),
            ("_jiuwen_a2x_blank_dataset", ""),
        ):
            if hasattr(self._instance, attr):
                try:
                    setattr(self._instance, attr, value)
                except Exception:
                    pass

    async def _close_a2x_client(self) -> None:
        """Close the mounted A2X client if initialized."""
        if self._a2x_client is None:
            self._a2x_config = {}
            self._a2x_blank_service_id = ""
            self._a2x_blank_dataset = ""
            self._clear_a2x_runtime_state()
            return
        client = self._a2x_client
        config = self._a2x_config
        self._a2x_client = None
        self._a2x_config = {}
        self._a2x_blank_service_id = ""
        self._a2x_blank_dataset = ""
        self._clear_a2x_runtime_state()
        close_timeout_raw = config.get("close_timeout", 5.0)
        try:
            close_timeout = max(float(close_timeout_raw), 0.1)
        except (TypeError, ValueError):
            close_timeout = 5.0
        try:
            await asyncio.wait_for(client.aclose(), timeout=close_timeout)
            logger.info("[JiuWenSwarmDeepAdapter] A2X Client closed")
        except TimeoutError:
            logger.warning(
                "[JiuWenSwarmDeepAdapter] A2X Client close timed out after %.1fs",
                close_timeout,
            )
        except Exception as exc:
            logger.warning(
                "[JiuWenSwarmDeepAdapter] A2X Client close failed: %s",
                exc,
                exc_info=True,
            )

    async def _init_a2x_client(self, config_base: dict[str, Any]) -> None:
        """Initialize and mount AsyncA2XRegistryClient on the adapter instance."""
        if self._a2x_client is not None:
            await self._close_a2x_client()

        client, a2x_config = await init_a2x_client(config_base)
        self._a2x_config = a2x_config
        self._a2x_client = client
        self._a2x_blank_service_id = ""
        self._a2x_blank_dataset = ""

    async def _try_init_a2x_client(self, config_base: dict[str, Any], *, reload: bool = False) -> None:
        """Best-effort A2X client init that never blocks agent startup."""
        try:
            resolved_config = self._get_a2x_config(config_base)
            if reload and self._a2x_client is not None and resolved_config == self._a2x_config:
                try:
                    await register_blank_agent_if_teammate(
                        self._a2x_client,
                        self._a2x_config,
                        source="deep-agent-reload",
                    )
                except Exception as exc:
                    logger.warning(
                        "[JiuWenSwarmDeepAdapter] A2X blank registration on reload failed; "
                        "reusing existing client: %s",
                        exc,
                    )
                registration = getattr(self._a2x_client, "_jiuwen_blank_agent_registration", {})
                if isinstance(registration, dict):
                    self._a2x_blank_service_id = str(registration.get("service_id") or "").strip()
                    self._a2x_blank_dataset = str(registration.get("dataset") or "").strip()
                self._sync_a2x_runtime_state()
                logger.info(
                    "[JiuWenSwarmDeepAdapter] A2X Client reused on reload: role=%s base_url=%s",
                    self._a2x_config.get("role", "teammate"),
                    self._a2x_config.get("base_url", ""),
                )
                return
            await self._init_a2x_client(config_base)
            await register_blank_agent_if_teammate(
                self._a2x_client,
                self._a2x_config,
                source="deep-agent-reload" if reload else "deep-agent-init",
            )
            registration = getattr(self._a2x_client, "_jiuwen_blank_agent_registration", {})
            if isinstance(registration, dict):
                self._a2x_blank_service_id = str(registration.get("service_id") or "").strip()
                self._a2x_blank_dataset = str(registration.get("dataset") or "").strip()
            self._sync_a2x_runtime_state()
            logger.info(
                "[JiuWenSwarmDeepAdapter] A2X Client %s: role=%s base_url=%s",
                "reinitialized on reload" if reload else "initialized successfully",
                self._a2x_config.get("role", "teammate"),
                self._a2x_config.get("base_url", ""),
            )
        except Exception as exc:
            self._a2x_client = None
            self._a2x_config = {}
            self._a2x_blank_service_id = ""
            self._a2x_blank_dataset = ""
            self._clear_a2x_runtime_state()
            logger.warning(
                "[JiuWenSwarmDeepAdapter] A2X Client %s failed, agent will continue to %s: %s",
                "reload initialization" if reload else "initialize",
                "run" if reload else "start",
                exc,
                exc_info=True,
            )

    @staticmethod
    def _is_acp_tool_profile(config: dict[str, Any] | None = None) -> bool:
        if not isinstance(config, dict):
            return False
        tool_profile = str(config.get("tool_profile") or "").strip().lower()
        if tool_profile:
            return tool_profile == "acp"
        channel_id = str(config.get("channel_id") or "").strip().lower()
        return channel_id == "acp"

    def _is_xiaoyi_channel(self) -> bool:
        """Whether this adapter is assembled for the Xiaoyi channel."""
        return str(self._instance_overrides.get("channel_id") or "").strip().lower() == "xiaoyi"

    def _mark_xiaoyi_client_app_ver(
        self, request_metadata: dict[str, Any] | None
    ) -> None:
        """从请求 metadata 记录 xiaoyi 端侧版本/设备类型（会话内稳定事实）。

        gateway 在每条 chat.send/resume 消息的 metadata.xiaoyi_app_ver /
        metadata.xiaoyi_device_type 透传（源自入站 systemVariables.app_ver /
        device_type）。装配期（会话 adapter 创建时）尚不可知，故由每请求的
        _update_runtime_config 首跑补记；只记非空值，与 gateway 侧"最后非空
        覆盖"口径一致。

        Args:
            request_metadata: 请求 metadata 字典；非 xiaoyi 渠道忽略。
        """
        if not self._is_xiaoyi_channel():
            return
        if not isinstance(request_metadata, dict):
            return
        app_ver = str(request_metadata.get("xiaoyi_app_ver") or "").strip()
        device_type = str(
            request_metadata.get("xiaoyi_device_type") or ""
        ).strip()
        if app_ver == self._client_app_ver and (
            device_type == self._client_device_type
        ):
            return
        if app_ver:
            self._client_app_ver = app_ver
        if device_type:
            self._client_device_type = device_type
        logger.info(
            "[JiuWenSwarmDeepAdapter] xiaoyi client app_ver=%s "
            "device_type=%s (ask_user tabs supported=%s)",
            self._client_app_ver or "-",
            self._client_device_type or "-",
            xiaoyi_ask_user_tabs_supported(
                self._client_app_ver, self._client_device_type
            ),
        )

    def _xiaoyi_interaction_supported(self) -> bool:
        """xiaoyi 端侧是否支持 AskUser 交互（选项卡出站/结构化应答）。

        非 xiaoyi 渠道不受此开关约束（恒 True）。xiaoyi 渠道按 app_ver /
        device_type 判定：达到对应门限（手机端 ASK_USER_TABS_MIN_APP_VER，
        手表端 smartWatch 走独立版本线 ASK_USER_TABS_MIN_WATCH_APP_VER）
        才开启；版本未上报/缺失按不支持处理（fail-closed——旧端侧不识别
        选项卡契约字段）。与 gateway 出站分流（xiaoyi_connect
        _ask_user_tabs_enabled）共用同一判定实现。
        """
        if not self._is_xiaoyi_channel():
            return True
        return xiaoyi_ask_user_tabs_supported(
            self._client_app_ver, self._client_device_type
        )

    def _filesystem_rail_enabled_for_profile(self) -> bool:
        raw = self._instance_overrides.get("enable_filesystem_rail", True)
        return bool(raw)

    def _skill_include_tools_for_profile(self) -> bool:
        if self._is_acp_tool_profile(self._instance_overrides):
            return False
        return self._filesystem_rail is None

    @staticmethod
    def _resolve_prompt_channel(session_id: str | None = None) -> str:
        """Resolve prompt channel from session id."""
        if not session_id:
            return "web"

        channel = session_id.split("_", 1)[0]
        if channel == "sess":
            return "web"
        if channel in {"acp", "cron", "heartbeat", "feishu", "web", "dingtalk", "wecom", "tui"}:
            return channel
        return "web"

    @staticmethod
    def _resolve_prompt_language() -> str:
        """Office mode always uses English for system prompts.

        Mirrors code mode: the system-prompt scaffolding (identity, safety,
        skills, task_execution, runtime/env sections) is fixed English so the
        monkey-patched ``safety_override`` / ``skills_goal_override`` sections
        also render in English. The user-facing response language is governed
        separately by :meth:`_resolve_output_language`.
        """
        return "en"

    def _resolve_runtime_language(self) -> str:
        """Resolve normalized runtime language shared by rails and tools.

        Returns the per-session override if set, otherwise English (the office
        profile default). ``_runtime_language_override`` is ``None`` in the
        main ``create_instance`` path so this returns ``"en"`` — driven into
        ``system_prompt_builder.language`` by ``_update_prompt_for_mode``,
        which in turn selects the English branch of SAFETY / skills / memory /
        subagent / context rails' cn/en content. Only
        ``configure_team_member_agent`` overrides this per team member.

        Note: user-visible rails/tools that produce directly user-facing UI
        (button labels, error messages, plan-mode notes) read
        ``_resolve_output_language`` directly instead, so they follow
        ``preferred_language`` while scaffolding stays English.
        """
        return self._runtime_language_override or "en"

    def _build_static_system_prompt_sections(self) -> tuple[PromptSection, ...]:
        """Return Work sections for the *final* runtime prompt builder.

        Subclasses select their own profile.  This must not return a rendered
        string: agent-core wraps a ``system_prompt`` string into one identity
        section, preventing runtime sections such as Tools from being ordered
        between Safety and later static guidance.
        """
        return build_work_system_prompt_sections()

    def _install_structured_static_prompt_sections(self) -> None:
        """Replace agent-core's flattened bootstrap prompt with real sections."""
        instance = self._instance
        if instance is None:
            return
        builder = getattr(instance, "system_prompt_builder", None)
        if builder is None:
            logger.warning(
                "[JiuWenSwarmDeepAdapter] structured static prompt skipped: no builder"
            )
            return

        sections = self._build_static_system_prompt_sections()
        # ``create_deep_agent(system_prompt=...)`` has stored the full static
        # prompt under this name at P10.  Replacing it is what allows dynamic
        # Tools (P14) to sit immediately after Safety (P13).
        for section in sections:
            builder.remove_section(section.name)
        for section in sections:
            builder.add_section(section)

        # ReActAgent re-reads prompt_template each turn.  Refresh it after the
        # identity section above is reduced from the old flattened blob to the
        # identity section alone; all remaining sections stay on the shared
        # builder and are rendered once by the normal rail path.
        apply_builder = getattr(instance, "apply_prompt_builder_to_react_agent", None)
        if callable(apply_builder):
            apply_builder()

    def _resolve_output_language(self) -> str:
        """Resolve user-facing output language for the Language section and
        runtime_state display.

        Distinct from prompt/runtime language (always ``en`` in office mode):
        reads ``config.yaml``'s ``preferred_language`` so the LLM can still be
        instructed to respond in the user's chosen language even though the
        system prompt itself is English. Mirrors code mode's
        ``_resolve_output_language``.
        """
        config_base = get_config()
        raw = str(config_base.get("preferred_language", "zh")).strip().lower()
        if raw == "zh":
            raw = "cn"
        return resolve_language(raw)

    def _resolve_model_name(self) -> str:
        """Resolve current model name from model request config."""
        if self._model_request_config and hasattr(self._model_request_config, "model_name"):
            return self._model_request_config.model_name or "unknown"
        return "unknown"

    def _resolve_session_git_snapshot(
        self,
        project_dir: str,
        session_id: str | None,
        head_file: str,
        run_git: Callable[[list[str]], str],
    ) -> _GitSnapshot:
        """Return this conversation's git snapshot, re-taking it if HEAD moved.

        The prompt these values feed states plainly that it is "the git status
        at the start of the conversation" which "will not update during the
        conversation" — but they used to be re-read on every turn, so editing a
        single file rewrote the system prompt mid-conversation. That breaks the
        prompt's own contract and, because the text sits in the cached prefix,
        invalidates the model's KV cache for every later turn.

        Working-tree edits therefore do not refresh it: the agent either made
        them itself (and has them in its history) or can run git on demand.
        Moving the checkout is different — a branch switch changes which
        branch a commit would land on, and invalidates status and recent
        commits wholesale — so HEAD is checked each turn and a move re-takes
        the snapshot. That check is a file read, not a subprocess, which is why
        it can run on the hot path at all.

        Args:
            project_dir: Directory the git commands run in.
            session_id: Conversation the snapshot belongs to; a new session
                takes a fresh one.
            head_file: Absolute path to the git directory's HEAD file.
            run_git: Callable running git in ``project_dir`` and returning
                stripped stdout, or an empty string on failure.

        Returns:
            The snapshot for this conversation and checkout.
        """
        cache_key = f"{project_dir}\0{session_id or ''}"
        head = _read_git_head(head_file)
        cached = self._session_git_snapshots.get(cache_key)
        if cached is not None and cached.head == head:
            return cached

        status_lines = run_git(["status", "--short"]).splitlines()
        snapshot = _GitSnapshot(
            head=head,
            branch=run_git(["rev-parse", "--abbrev-ref", "HEAD"]) or "HEAD",
            status="\n".join(status_lines[:50]),
            recent_commits=run_git(["log", "--oneline", "-5"]),
        )
        self._session_git_snapshots[cache_key] = snapshot
        return snapshot

    def _write_runtime_state(
        self,
        mode: str,
        language: str,
        channel: str,
        *,
        session_id: str | None = None,
        project_dir: str | None = None,
    ) -> None:
        """将当前运行时状态写入 config 目录下按 session 隔离的 runtime_state 文件。"""
        try:
            git_branch = "N/A"
            git_main_branch = ""
            git_status = ""
            git_recent_commits = ""
            git_user = ""

            git_bin = which("git")
            if git_bin and project_dir and os.path.isdir(project_dir):

                def _run_git(args: list[str]) -> str:
                    result = subprocess.run(
                        [git_bin, *args],
                        capture_output=True,
                        text=True,
                        timeout=5,
                        cwd=project_dir,
                    )
                    return result.stdout.strip() if result.returncode == 0 else ""

                try:
                    stable_facts = _resolve_stable_git_facts(git_bin, project_dir, _run_git)
                    if stable_facts.is_repo:
                        git_user = stable_facts.user_name
                        git_main_branch = stable_facts.main_branch
                        snapshot = self._resolve_session_git_snapshot(
                            project_dir,
                            session_id,
                            stable_facts.head_file,
                            _run_git,
                        )
                        git_branch = snapshot.branch
                        git_status = snapshot.status
                        git_recent_commits = snapshot.recent_commits
                except Exception:
                    pass

            state = {
                "model": self._resolve_model_name(),
                "available_models": get_model_names(),
                # Persist the stable machine value. Localized mode labels are UI
                # copy and must not create a false runtime-state change.
                "mode": mode,
                "language": language,
                "channel": channel,
                "agent": self._agent_name,
                "platform": f"{platform.system()} {platform.machine()}",
                "python": platform.python_version(),
                "git_branch": git_branch,
                "git_main_branch": git_main_branch,
                "git_status": git_status,
                "git_recent_commits": git_recent_commits,
                "git_user": git_user,
            }
            path = get_runtime_state_path(session_id)
            path.parent.mkdir(parents=True, exist_ok=True)
            with open(path, "w", encoding="utf-8") as f:
                yaml.safe_dump(state, f, allow_unicode=True, sort_keys=False)
        except Exception as exc:
            logger.debug("[JiuWenSwarmDeepAdapter] write runtime_state failed: %s", exc)

    @staticmethod
    def _browser_runtime_enabled() -> bool:
        """Whether browser runtime support is enabled for DeepAgent subagent wiring."""
        value = (
            str(
                os.getenv("PLAYWRIGHT_RUNTIME_MCP_ENABLED")
                or os.getenv("BROWSER_RUNTIME_MCP_ENABLED")
                or ""
            )
            .strip()
            .lower()
        )
        return value in {"1", "true", "yes", "on"}

    @staticmethod
    def _resolve_managed_browser_binary_from_config(
        config_base: dict[str, Any] | None = None,
    ) -> str:
        """Resolve managed-browser binary from saved browser config."""
        if config_base is None:
            config_base = get_config()
        if not isinstance(config_base, dict):
            return ""
        config = resolve_env_vars(config_base)
        browser_cfg = config.get("browser", {}) if isinstance(config, dict) else {}
        if not isinstance(browser_cfg, dict):
            return ""
        chrome_path = browser_cfg.get("chrome_path", "")
        if isinstance(chrome_path, str):
            return chrome_path.strip()
        if not isinstance(chrome_path, dict):
            return ""
        platform_map = {
            "win32": "windows",
            "cygwin": "windows",
            "darwin": "macos",
            "linux": "linux",
            "linux2": "linux",
        }
        os_key = platform_map.get(os.sys.platform, "default")
        for key in (os_key, "default"):
            value = chrome_path.get(key, "")
            if isinstance(value, str) and value.strip():
                return value.strip()
        return ""

    @staticmethod
    def _resolve_headless_from_config(
        config_base: dict[str, Any] | None = None,
    ) -> bool:
        """Read browser.headless from config (default True = headless)."""
        try:
            if config_base is None:
                config_base = get_config()
            if not isinstance(config_base, dict):
                return True
            browser_cfg = config_base.get("browser", {})
            if not isinstance(browser_cfg, dict):
                return True
            headless = browser_cfg.get("headless", True)
            return bool(headless) if isinstance(headless, bool) else True
        except Exception:
            return True

    def _sync_browser_runtime_environment(
        self,
        config_base: dict[str, Any] | None = None,
    ) -> None:
        """Synchronize browser launch settings before browser runtimes are built."""
        headless = self._resolve_headless_from_config(config_base)
        mcp_args_raw = (
            os.getenv("PLAYWRIGHT_MCP_ARGS") or "-y @playwright/mcp@latest"
        ).strip()
        mcp_args = (
            mcp_args_raw.split()
            if mcp_args_raw
            else ["-y", "@playwright/mcp@latest"]
        )
        mcp_args = [arg for arg in mcp_args if arg != "--headless"]
        if headless:
            mcp_args.append("--headless")
            os.environ["BROWSER_MANAGED_ARGS"] = "--headless=new"
        else:
            os.environ.pop("BROWSER_MANAGED_ARGS", None)
        os.environ["PLAYWRIGHT_MCP_ARGS"] = " ".join(mcp_args)
        chrome_path = self._resolve_managed_browser_binary_from_config(config_base)
        if chrome_path:
            os.environ["BROWSER_MANAGED_BINARY"] = chrome_path
        else:
            os.environ.pop("BROWSER_MANAGED_BINARY", None)

        logger.info(
            "[%s] browser runtime config: headless=%s, chrome_path=%s",
            type(self).__name__,
            headless,
            chrome_path or "<auto>",
        )

    @staticmethod
    def _is_subagent_enabled(subagent_cfg: Any) -> bool:
        """Treat only explicit `enabled: true` as enabled."""
        return isinstance(subagent_cfg, dict) and bool(subagent_cfg.get("enabled", False))

    @staticmethod
    def _is_subagent_default_enabled(subagent_cfg: Any) -> bool:
        """Default-enabled subagent: enabled unless explicitly set to false."""
        if not isinstance(subagent_cfg, dict):
            return True  # no config → default enabled
        return subagent_cfg.get("enabled", True) is not False

    def _build_configured_subagents(
        self,
        model: Model,
        config: dict[str, Any],
        config_base: dict[str, Any] | None = None,
    ) -> tuple[list[Any] | None, bool]:
        """Build configured research + browser subagents (agent 模式)."""
        react_cfg = config if isinstance(config, dict) else {}
        subagents_cfg = react_cfg.get("subagents")

        resolved_language = self._resolve_runtime_language()
        workspace = self._workspace_dir or "./"
        subagents: list[Any] = []
        should_add_general_purpose = False

        if isinstance(subagents_cfg, dict):
            general_agent_cfg = subagents_cfg.get("general_agent")
            if self._is_subagent_enabled(general_agent_cfg):
                should_add_general_purpose = True

            research_agent_cfg = subagents_cfg.get("research_agent")
            if self._is_subagent_enabled(research_agent_cfg):
                subagents.append(
                    build_research_agent_config(
                        model,
                        workspace=workspace,
                        language=resolved_language,
                        max_iterations=parse_int(
                            research_agent_cfg.get("max_iterations"),
                            react_cfg.get("max_iterations", 15),
                        ),
                    )
                )

        browser_agent_cfg = (
            subagents_cfg.get("browser_agent") if isinstance(subagents_cfg, dict) else {}
        )

        # Swarm members and the main browser subagent read these variables when
        # their browser runtimes are built.
        self._sync_browser_runtime_environment(config_base)

        browser_enabled = self._browser_runtime_enabled()
        if browser_enabled:
            if not str(os.getenv("BROWSER_DRIVER") or "").strip():
                os.environ["BROWSER_DRIVER"] = "managed"
                logger.info(
                    "[JiuWenSwarmDeepAdapter] browser subagent enabled without BROWSER_DRIVER; "
                    "defaulting to managed mode"
                )
            subagents.append(
                build_browser_agent_config(
                    model,
                    workspace=workspace,
                    language=resolved_language,
                    max_iterations=parse_int(
                        (
                            browser_agent_cfg.get("max_iterations")
                            if isinstance(browser_agent_cfg, dict)
                            else None
                        ),
                        DEFAULT_BROWSER_AGENT_MAX_ITERATIONS,
                    ),
                )
            )
        elif (
            isinstance(subagents_cfg, dict)
            and isinstance(browser_agent_cfg, dict)
            and browser_agent_cfg
        ):
            logger.info(
                "[JiuWenSwarmDeepAdapter] browser_agent config detected but browser runtime is not enabled; "
                "skipping browser subagent registration"
            )

        # ── 加载自定义 agent（.jiuwenswarm/agents/*.md）──
        try:
            subagents.extend(
                _load_custom_subagents(
                    self._workspace_dir, subagents_cfg, model, workspace,
                    __name__, model_cache=self._model_cache,
                )
            )
        except Exception:
            logger.warning(
                "[JiuWenSwarmDeepAdapter] failed to load custom agents",
                exc_info=True,
            )

        return subagents or None, should_add_general_purpose

    @staticmethod
    def _build_mcp_server_config(entry: dict[str, Any]) -> McpServerConfig | None:
        # 传入 server_id_scope 生成稳定的 server_id，避免 reload 时重复注册导致进程泄漏
        return build_mcp_server_config(entry, server_id_scope="jiuwenswarm")

    @staticmethod
    def _extract_enabled_mcp_server_entries(config_base: dict[str, Any]) -> list[dict[str, Any]]:
        return extract_enabled_mcp_server_entries(config_base)

    async def _register_mcp_server(self, cfg: McpServerConfig, *, tag: str) -> bool:
        if self._instance is None:
            return False
        # Pre-flight reachability check for HTTP-based MCP servers. If the host
        # is down we skip registration here instead of entering the mcp
        # streamable-http context — otherwise openjiuwen leaks orphaned anyio
        # background tasks on the failed initialize() and logs noisy
        # ``aclose()``/cancel-scope RuntimeErrors.
        reachable, reason = await preflight_mcp_server_reachable(cfg)
        if not reachable:
            logger.warning(
                "[JiuWenSwarmDeepAdapter] MCP server unreachable, skipping registration: "
                "name=%s transport=%s path=%s reason=%s",
                cfg.server_name, cfg.client_type, cfg.server_path, reason,
            )
            return False
        try:
            result = await Runner.resource_mgr.add_mcp_server(cfg, tag=tag)
            ok = True
            if result is not None:
                is_ok = getattr(result, "is_ok", None)
                if callable(is_ok):
                    ok = bool(is_ok())
                elif isinstance(result, bool):
                    ok = result
            if ok:
                server_id = str(getattr(cfg, "server_id", "") or "").strip()
                if not server_id:
                    logger.warning(
                        "[JiuWenSwarmDeepAdapter] MCP server_id missing after registration: %s", cfg
                    )
                    return False
                self._instance.ability_manager.add(cfg)
                self._registered_mcp_server_ids.add(server_id)
                self._registered_mcp_servers[server_id] = cfg
                return True
            logger.warning(
                "[JiuWenSwarmDeepAdapter] MCP server register failed: %s", cfg.server_name
            )
            return False
        except Exception as exc:
            logger.warning("[JiuWenSwarmDeepAdapter] MCP server register failed: %s", exc)
            return False

    async def _unregister_mcp_server(self, server_id: str) -> None:
        if self._instance is None:
            return
        cfg = self._registered_mcp_servers.get(server_id)
        server_name = getattr(cfg, "server_name", "") if cfg is not None else ""
        try:
            await Runner.resource_mgr.remove_mcp_server(server_id)
        except Exception as exc:
            logger.warning("[JiuWenSwarmDeepAdapter] MCP server remove failed: %s", exc)
        if server_name:
            try:
                self._instance.ability_manager.remove(server_name)
            except Exception as exc:
                logger.warning("[JiuWenSwarmDeepAdapter] MCP ability remove failed: %s", exc)
        self._registered_mcp_server_ids.discard(server_id)
        self._registered_mcp_servers.pop(server_id, None)

    async def _register_mcp_servers_from_config(
        self, config_base: dict[str, Any], *, tag: str = "agent.main"
    ) -> None:
        enabled_entries = self._extract_enabled_mcp_server_entries(config_base)
        for entry in enabled_entries:
            cfg = self._build_mcp_server_config(entry)
            if cfg is None:
                logger.warning(
                    "[JiuWenSwarmDeepAdapter] skip invalid mcp server entry: %s",
                    entry.get("name", "<unknown>"),
                )
                continue
            await self._register_mcp_server(cfg, tag=tag)

    async def _sync_mcp_servers_for_runtime(
        self, config_base: dict[str, Any], *, tag: str = "agent.reload"
    ) -> None:
        if self._instance is None:
            return
        enabled_entries = self._extract_enabled_mcp_server_entries(config_base)
        desired_by_name: dict[str, McpServerConfig] = {}
        for entry in enabled_entries:
            cfg = self._build_mcp_server_config(entry)
            if cfg is None:
                logger.warning(
                    "[JiuWenSwarmDeepAdapter] skip invalid mcp server entry: %s",
                    entry.get("name", "<unknown>"),
                )
                continue
            server_name = str(getattr(cfg, "server_name", "") or "").strip()
            if not server_name:
                logger.warning(
                    "[JiuWenSwarmDeepAdapter] skip mcp server without server_name: %s",
                    entry.get("name", "<unknown>"),
                )
                continue
            desired_by_name[server_name] = cfg

        current_by_name: dict[str, tuple[str, McpServerConfig]] = {}
        for server_id, cfg in self._registered_mcp_servers.items():
            server_name = str(getattr(cfg, "server_name", "") or "").strip()
            if not server_name or server_name in current_by_name:
                continue
            current_by_name[server_name] = (server_id, cfg)

        current_names = set(current_by_name.keys())
        desired_names = set(desired_by_name.keys())
        to_remove = current_names - desired_names
        to_add = desired_names - current_names
        to_check = current_names & desired_names

        for server_name in to_remove:
            server_id = current_by_name[server_name][0]
            await self._unregister_mcp_server(server_id)

        for server_name in to_add:
            await self._register_mcp_server(desired_by_name[server_name], tag=tag)

        for server_name in to_check:
            server_id, current_cfg = current_by_name[server_name]
            desired_cfg = desired_by_name[server_name]
            current_sig = {
                "server_name": getattr(current_cfg, "server_name", None),
                "client_type": getattr(current_cfg, "client_type", None),
                "server_path": getattr(current_cfg, "server_path", None),
                "params": getattr(current_cfg, "params", None),
                "auth_headers": getattr(current_cfg, "auth_headers", None),
                "auth_query_params": getattr(current_cfg, "auth_query_params", None),
            }
            desired_sig = {
                "server_name": getattr(desired_cfg, "server_name", None),
                "client_type": getattr(desired_cfg, "client_type", None),
                "server_path": getattr(desired_cfg, "server_path", None),
                "params": getattr(desired_cfg, "params", None),
                "auth_headers": getattr(desired_cfg, "auth_headers", None),
                "auth_query_params": getattr(desired_cfg, "auth_query_params", None),
            }
            if json.dumps(current_sig, sort_keys=True, default=str) == json.dumps(
                desired_sig, sort_keys=True, default=str
            ):
                continue
            await self._unregister_mcp_server(server_id)
            await self._register_mcp_server(desired_cfg, tag=tag)

    @staticmethod
    def _build_vision_model_config(
        config_base: dict[str, Any],
    ) -> VisionModelConfig | None:
        """Build DeepAgent vision config from service config/env mapping."""
        return build_vision_model_config(config_base)

    @staticmethod
    def _build_audio_model_config(
        config_base: dict[str, Any],
    ) -> AudioModelConfig | None:
        """Build DeepAgent audio config from service config/env mapping."""
        if not complete_multimodal_model_configured(config_base, "audio"):
            logger.info(
                "[JiuWenSwarmDeepAdapter] audio tools skipped: models.audio requires "
                "api_key, api_base, and model_name in config.yaml"
            )
            return None
        apply_audio_model_config_from_yaml(config_base)
        api_key = str(os.getenv("AUDIO_API_KEY", "")).strip()
        base_url = str(os.getenv("AUDIO_BASE_URL") or os.getenv("AUDIO_API_BASE") or "").strip()
        if not api_key or not base_url:
            logger.info("[JiuWenSwarmDeepAdapter] audio tools skipped: incomplete config")
            return None
        transcription_model = str(
            os.getenv("AUDIO_TRANSCRIPTION_MODEL") or os.getenv("AUDIO_MODEL_NAME") or ""
        ).strip()
        question_answering_model = str(
            os.getenv("AUDIO_QUESTION_ANSWERING_MODEL") or os.getenv("AUDIO_MODEL_NAME") or ""
        ).strip()
        config_kwargs: dict[str, Any] = {
            "api_key": api_key,
            "base_url": base_url,
            "max_retries": parse_int(os.getenv("AUDIO_MAX_RETRIES"), 3),
            "http_timeout": parse_int(os.getenv("AUDIO_HTTP_TIMEOUT"), 20),
            "max_audio_bytes": parse_int(
                os.getenv("AUDIO_MAX_AUDIO_BYTES"),
                25 * 1024 * 1024,
            ),
        }
        acr_access_key = str(os.getenv("ACR_ACCESS_KEY", "")).strip()
        acr_access_secret = str(os.getenv("ACR_ACCESS_SECRET", "")).strip()
        acr_base_url = str(os.getenv("ACR_BASE_URL", "")).strip()
        if acr_access_key:
            config_kwargs["acr_access_key"] = acr_access_key
        if acr_access_secret:
            config_kwargs["acr_access_secret"] = acr_access_secret
        if acr_base_url:
            config_kwargs["acr_base_url"] = acr_base_url
        if transcription_model:
            config_kwargs["transcription_model"] = transcription_model
        if question_answering_model:
            config_kwargs["question_answering_model"] = question_answering_model
        return AudioModelConfig(**config_kwargs)

    @staticmethod
    def _build_video_model_config(
        config_base: dict[str, Any],
    ) -> bool:
        """Build DeepAgent video config from service config/env mapping."""
        apply_video_model_config_from_yaml(config_base)
        if not complete_multimodal_model_configured(config_base, "video"):
            logger.info(
                "[JiuWenSwarmDeepAdapter] skip video_understanding: models.video requires "
                "api_key, api_base, and model_name in config.yaml"
            )
            return False
        video_api_key = str(os.getenv("VIDEO_API_KEY", "")).strip()
        video_api_base = str(os.getenv("VIDEO_API_BASE", "")).strip()
        video_model_name = str(os.getenv("VIDEO_MODEL_NAME", "")).strip()
        if not video_api_key or not video_api_base or not video_model_name:
            logger.info("[JiuWenSwarmDeepAdapter] video tools skipped: incomplete config")
            return False
        return True

    @staticmethod
    def _build_image_gen_model_config(
        config_base: dict[str, Any],
    ) -> bool:
        """Build DeepAgent image generation config from service config/env mapping."""
        apply_image_gen_model_config_from_yaml(config_base)
        if not os.getenv("IMAGE_GEN_API_KEY"):
            logger.info("[JiuWenSwarmDeepAdapter] image_gen tool skipped: incomplete config")
            return False
        return True

    def _iter_runtime_audio_tools(self, agent_id: str | None) -> list[Any]:
        """Return metadata-only audio tools unless a complete audio model is configured."""
        cfg = self._audio_model_config or AudioModelConfig()
        tools = list(
            create_audio_tools(
                language=self._resolve_prompt_language(),
                audio_model_config=cfg,
                agent_id=agent_id,
            )
        )
        if self._audio_model_config is not None:
            return tools
        return [tool for tool in tools if tool.card.name == "audio_metadata"]

    def _refresh_multimodal_configs(
        self,
        config_base: dict[str, Any],
    ) -> None:
        """Refresh cached multimodal configs and live tool instances."""
        self._vision_model_config = self._build_vision_model_config(config_base)
        self._audio_model_config = self._build_audio_model_config(config_base)
        self._video_model_config = self._build_video_model_config(config_base)
        self._image_gen_model_config = self._build_image_gen_model_config(config_base)

        for tool in self._vision_tools:
            tool.vision_model_config = self._vision_model_config
        for tool in self._audio_tools:
            tool.audio_model_config = self._audio_model_config or AudioModelConfig()

    def _sync_tool_group(
        self,
        *,
        current_tools: list[Any],
        registered: bool,
        enabled: bool,
        create_fn: Callable[[], list[Any]],
        warn_label: str,
    ) -> tuple[list[Any], bool]:
        """统一处理一组工具的热更新：启用时注册，禁用时移除。

        Ownership is read off each card (``ToolCard.stateless``), the same way
        ``_get_tool_cards`` registers the group on the create path, so a reload
        cannot re-register a group under a different id than it was built with.
        A group that must stay shared declares it inside its ``create_fn``.

        Args:
            current_tools: Currently registered instances of this group.
            registered: Whether the group is registered right now.
            enabled: Whether config wants the group enabled.
            create_fn: Builds fresh instances when the group turns on.
            warn_label: Group name used in the failure log line.

        Returns:
            (updated_tools, updated_registered)
        """
        if not enabled:
            if registered:
                self._remove_registered_tools(current_tools)
                self._prune_tool_cards({t.card.name for t in current_tools})
            return [], False
        if not registered:
            try:
                new_tools = create_fn()
                owner_id = self._tool_owner_id()
                for tool in new_tools:
                    register_tool(tool, owner_id)
                    self._append_tool_card(tool.card)
                    if self._instance is not None and hasattr(self._instance, "ability_manager"):
                        self._instance.ability_manager.add(tool.card)
                return new_tools, bool(new_tools)
            except Exception as exc:
                logger.warning("[JiuWenSwarmDeepAdapter] %s reload failed: %s", warn_label, exc)
                return [], False
        return current_tools, registered

    def _remove_registered_tools(self, tools: list[Any]) -> None:
        """Remove tool instances from ability manager and resource manager.

        Only agent-owned registrations leave the process-global resource
        manager; a shared instance is dropped from this agent's ability manager
        alone, because other adapters may still be running on it.
        """
        if not tools:
            return
        for tool in tools:
            try:
                unregister_tool(tool)
            except Exception as exc:
                logger.warning(
                    "[JiuWenSwarmDeepAdapter] remove tool failed: %s",
                    exc,
                )
            if self._instance is not None and hasattr(
                self._instance,
                "ability_manager",
            ):
                try:
                    self._instance.ability_manager.remove(tool.card.name)
                except Exception:
                    logger.debug(
                        "[JiuWenSwarmDeepAdapter] ability remove skipped for %s",
                        tool.card.name,
                        exc_info=True,
                    )

    def _append_tool_card(self, card: ToolCard) -> None:
        """Append tool card if it is not already tracked."""
        if self._tool_cards is None:
            self._tool_cards = []
        existing_names = {
            item.card.name if hasattr(item, "card") else item.name for item in self._tool_cards
        }
        if card.name not in existing_names:
            self._tool_cards.append(card)

    def _prioritize_paid_search_tool_card(self) -> None:
        """Keep paid_search before free_search when both cards are present."""
        if not self._tool_cards:
            return
        paid_cards = [
            item
            for item in self._tool_cards
            if (item.card.name if hasattr(item, "card") else item.name) == "paid_search"
        ]
        if not paid_cards:
            return
        remaining_cards = [
            item
            for item in self._tool_cards
            if (item.card.name if hasattr(item, "card") else item.name) != "paid_search"
        ]
        free_index = next(
            (
                idx
                for idx, item in enumerate(remaining_cards)
                if (item.card.name if hasattr(item, "card") else item.name) == "free_search"
            ),
            0,
        )
        self._tool_cards = remaining_cards[:free_index] + paid_cards + remaining_cards[free_index:]

    def _prune_tool_cards(self, tool_names: set[str]) -> None:
        """Remove tracked tool cards by tool name."""
        if not self._tool_cards:
            return
        self._tool_cards = [
            item
            for item in self._tool_cards
            if (item.card.name if hasattr(item, "card") else item.name) not in tool_names
        ]

    def _drop_tool_names_from_runtime(self, tool_names: set[str] | frozenset[str]) -> None:
        """Best-effort removal for tool cards that may predate tracked tool instances."""
        if not tool_names:
            return
        card_ids = set(tool_names)
        for item in self._tool_cards or []:
            card = item.card if hasattr(item, "card") else item
            if getattr(card, "name", None) in tool_names:
                card_ids.add(getattr(card, "id", None) or card.name)
        self._prune_tool_cards(set(tool_names))
        if self._instance is not None and hasattr(self._instance, "ability_manager"):
            for tool_name in tool_names:
                try:
                    self._instance.ability_manager.remove(tool_name)
                except Exception:
                    logger.debug(
                        "[JiuWenSwarmDeepAdapter] ability remove skipped for %s",
                        tool_name,
                        exc_info=True,
                    )
        for tool_id in card_ids:
            try:
                Runner.resource_mgr.remove_tool(tool_id)
            except Exception:
                logger.debug(
                    "[JiuWenSwarmDeepAdapter] resource remove skipped for %s",
                    tool_id,
                    exc_info=True,
                )

    def _create_skill_retrieval_tools(self) -> list[Any]:
        """Create Agentic skill retrieval tools using the current visible-skill provider.

        Declared shared: skill retrieval reads a process-wide skill index, and
        splitting it per session adapter would give each one its own view of a
        catalogue that is meant to be common.
        """
        if not is_skill_retrieval_enabled():
            logger.info("[JiuWenSwarmDeepAdapter] SkillRetrievalToolkit skipped: disabled")
            return []
        skill_retrieval_toolkit = SkillRetrievalToolkit(
            manager=self._skill_manager,
            visible_skill_names=self._visible_skill_names_for_list_skill,
        )
        tools = mark_stateless(skill_retrieval_toolkit.get_tools())
        logger.info(
            "[JiuWenSwarmDeepAdapter] SkillRetrievalToolkit built: tools=%s",
            [tool.card.name for tool in tools],
        )
        return tools

    @staticmethod
    def _skill_retrieval_tools_enabled_for_runtime(
        config_base: dict[str, Any] | None = None,
    ) -> bool:
        """Return whether runtime tool sync should expose Agentic skill retrieval tools."""
        return is_skill_retrieval_enabled()

    def _sync_skill_retrieval_tools_for_runtime(
        self,
        config_base: dict[str, Any] | None = None,
    ) -> None:
        """Sync Agentic skill retrieval tool registration after config reload."""
        enabled = self._skill_retrieval_tools_enabled_for_runtime(config_base)
        tools, registered = self._sync_tool_group(
            current_tools=self._skill_retrieval_tools,
            registered=self._skill_retrieval_tools_registered,
            enabled=enabled,
            create_fn=self._create_skill_retrieval_tools,
            warn_label="skill retrieval tools",
        )
        self._skill_retrieval_tools = tools
        self._skill_retrieval_tools_registered = registered
        if not enabled:
            self._drop_tool_names_from_runtime(_SKILL_RETRIEVAL_TOOL_NAMES)

    async def _sync_skill_retrieval_prompt_rail_for_runtime(
        self,
        config_base: dict[str, Any] | None = None,
    ) -> None:
        """Sync Agentic skill retrieval prompt rail after config reload."""
        if self._instance is None:
            return

        enabled = self._skill_retrieval_tools_enabled_for_runtime(config_base)
        rail = self._skill_retrieval_prompt_rail
        if enabled:
            if rail is not None:
                return
            rail = self._build_skill_retrieval_prompt_rail()
            if rail is None:
                return
            try:
                await self._instance.register_rail(rail)
            except Exception as exc:
                self._skill_retrieval_prompt_rail = None
                logger.warning(
                    "[JiuWenSwarmDeepAdapter] SkillRetrievalPromptRail reload failed: %s",
                    exc,
                )
                return
            self._skill_retrieval_prompt_rail = rail
            logger.info("[JiuWenSwarmDeepAdapter] SkillRetrievalPromptRail registered")
            return

        if rail is None:
            return
        try:
            await self._instance.unregister_rail(rail)
        except Exception as exc:
            logger.warning(
                "[JiuWenSwarmDeepAdapter] SkillRetrievalPromptRail unregister failed: %s",
                exc,
            )
        finally:
            self._skill_retrieval_prompt_rail = None

    def _sync_multimodal_tools_for_runtime(self) -> None:
        """Sync multimodal tool registration after config reload."""
        # The owner id, not ``card.id``: these instances are agent-owned, and a
        # reload must rebuild them under the same owner the create path used.
        agent_id = self._tool_owner_id()
        self._vision_tools, self._vision_tools_registered = self._sync_tool_group(
            current_tools=self._vision_tools,
            registered=self._vision_tools_registered,
            enabled=self._vision_model_config is not None,
            create_fn=lambda: create_vision_tools(
                language=self._resolve_prompt_language(),
                vision_model_config=self._vision_model_config,
                agent_id=agent_id,
            ),
            warn_label="vision tools",
        )

        # Audio tools (including the otherwise always-visible audio_metadata)
        # are deliberately excluded from the Xiaoyi Work default set.
        self._audio_tools, self._audio_tools_registered = self._sync_tool_group(
            current_tools=self._audio_tools,
            registered=self._audio_tools_registered,
            enabled=False,
            create_fn=list,
            warn_label="audio tools",
        )

        _, self._video_tool_registered = self._sync_tool_group(
            current_tools=mark_stateless([video_understanding]),
            registered=self._video_tool_registered,
            enabled=(
                bool(self._video_model_config)
                and not _runtime_tool_is_disabled("video_understanding")
            ),
            create_fn=lambda: mark_stateless([video_understanding]),
            warn_label="video tool",
        )

        if self._image_gen_model_config or self._image_gen_tool_registered:
            image_tool = _load_generate_image()
            image_tools = mark_stateless([image_tool])

            def image_create_fn(tool: Any = image_tool) -> list[Any]:
                return mark_stateless([tool])
        else:
            image_tools = []

            def image_create_fn() -> list[Any]:
                return []
        _, self._image_gen_tool_registered = self._sync_tool_group(
            current_tools=image_tools,
            registered=self._image_gen_tool_registered,
            enabled=bool(self._image_gen_model_config),
            create_fn=image_create_fn,
            warn_label="generate_image tool",
        )

    def _sync_paid_search_tool_for_runtime(self) -> None:
        """Sync paid-search tool registration after config reload."""
        # The owner id, not ``card.id``; see ``_sync_multimodal_tools_for_runtime``.
        agent_id = self._tool_owner_id()
        tools, self._paid_search_registered = self._sync_tool_group(
            current_tools=[self._paid_search_tool] if self._paid_search_tool else [],
            registered=self._paid_search_registered,
            enabled=is_paid_search_enabled(),
            create_fn=lambda: [
                WebPaidSearchTool(
                    language=self._resolve_prompt_language(), agent_id=agent_id
                )
            ],
            warn_label="paid search tool",
        )
        self._paid_search_tool = tools[0] if tools else None
        if self._paid_search_tool is not None:
            self._prioritize_paid_search_tool_card()

    def _sync_symphony_tools_for_runtime(self, config_base: dict[str, Any]) -> None:
        """Sync Symphony tool registration after config reload."""
        try:
            enabled = bool(load_symphony_config(config_base).enabled)
        except Exception as exc:
            logger.warning(
                "[JiuWenSwarmDeepAdapter] symphony config reload failed: %s",
                exc,
            )
            enabled = False
        self._symphony_tools, self._symphony_tools_registered = self._sync_tool_group(
            current_tools=self._symphony_tools,
            registered=self._symphony_tools_registered,
            enabled=enabled,
            create_fn=lambda: mark_stateless(SymphonyToolkit().get_tools(config_base)),
            warn_label="symphony tools",
        )

    @staticmethod
    async def set_checkpoint() -> None:
        await ensure_persistent_checkpointer()

    @classmethod
    def _normalize_reload_value(cls, value: Any) -> Any:
        """Normalize config-like values for stable hot-reload comparisons."""
        if value is None or isinstance(value, (str, int, float, bool)):
            return value
        if isinstance(value, dict):
            return {
                str(key): cls._normalize_reload_value(val)
                for key, val in sorted(value.items(), key=lambda item: str(item[0]))
            }
        if isinstance(value, (list, tuple)):
            return [cls._normalize_reload_value(item) for item in value]
        if isinstance(value, set):
            normalized_items = [cls._normalize_reload_value(item) for item in value]
            return sorted(normalized_items, key=repr)
        if hasattr(value, "model_dump"):
            try:
                return cls._normalize_reload_value(value.model_dump(mode="json"))
            except TypeError:
                return cls._normalize_reload_value(value.model_dump())
        if hasattr(value, "dict"):
            return cls._normalize_reload_value(value.dict())
        if hasattr(value, "value") and not isinstance(value, (bytes, bytearray)):
            return cls._normalize_reload_value(value.value)
        if hasattr(value, "__dataclass_fields__"):
            return cls._normalize_reload_value(
                {field: getattr(value, field) for field in value.__dataclass_fields__}
            )
        if hasattr(value, "__dict__"):
            return cls._normalize_reload_value(vars(value))
        return repr(value)

    @classmethod
    def _stable_reload_fingerprint(cls, value: Any) -> str:
        normalized = cls._normalize_reload_value(value)
        payload = json.dumps(normalized, sort_keys=True, ensure_ascii=False, default=str)
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()

    @classmethod
    def _model_reload_fingerprint(cls, deep_cfg: Any | None) -> str | None:
        if deep_cfg is None:
            return None
        model = getattr(deep_cfg, "model", None)
        if model is None:
            return None
        return cls._stable_reload_fingerprint(
            {
                "model": {
                    "model_client_config": getattr(model, "model_client_config", None),
                    "model_config": getattr(model, "model_config", None),
                },
                "enable_task_loop": getattr(deep_cfg, "enable_task_loop", False),
                "max_iterations": getattr(deep_cfg, "max_iterations", None),
                "context_engine_config": getattr(deep_cfg, "context_engine_config", None),
            }
        )

    @classmethod
    def _system_prompt_reload_fingerprint(cls, deep_cfg: Any | None) -> str | None:
        if deep_cfg is None:
            return None
        system_prompt = getattr(deep_cfg, "system_prompt", None)
        if system_prompt is None:
            return None
        return cls._stable_reload_fingerprint(
            {
                "system_prompt": system_prompt,
                "language": getattr(deep_cfg, "language", None),
                "prompt_mode": getattr(deep_cfg, "prompt_mode", None),
            }
        )

    def _previous_model_reload_fingerprint(self) -> str | None:
        if self._last_reload_model_fingerprint is not None:
            return self._last_reload_model_fingerprint
        previous_config = getattr(self._instance, "_deep_config", None)
        return self._model_reload_fingerprint(previous_config)

    def _previous_system_prompt_reload_fingerprint(self) -> str | None:
        if self._last_reload_system_prompt_fingerprint is not None:
            return self._last_reload_system_prompt_fingerprint
        previous_config = getattr(self._instance, "_deep_config", None)
        return self._system_prompt_reload_fingerprint(previous_config)

    def _omit_unchanged_reload_fields(
        self,
        deep_cfg: DeepAgentConfig,
    ) -> tuple[dict[str, Any], dict[str, str]]:
        omitted_fields: dict[str, Any] = {}
        reload_fingerprints: dict[str, str] = {}

        model = getattr(deep_cfg, "model", None)
        model_fingerprint = self._model_reload_fingerprint(deep_cfg)
        if model_fingerprint is not None:
            previous_model_fingerprint = self._previous_model_reload_fingerprint()
            if previous_model_fingerprint == model_fingerprint:
                omitted_fields["model"] = model
                deep_cfg.model = None
                logger.debug(
                    "[JiuWenSwarmDeepAdapter] skip unchanged model config during hot reload"
                )
            reload_fingerprints["model"] = model_fingerprint

        system_prompt = getattr(deep_cfg, "system_prompt", None)
        prompt_fingerprint = self._system_prompt_reload_fingerprint(deep_cfg)
        if prompt_fingerprint is not None:
            previous_prompt_fingerprint = self._previous_system_prompt_reload_fingerprint()
            if previous_prompt_fingerprint == prompt_fingerprint:
                omitted_fields["system_prompt"] = system_prompt
                deep_cfg.system_prompt = None
                logger.debug(
                    "[JiuWenSwarmDeepAdapter] skip unchanged system prompt during hot reload"
                )
            reload_fingerprints["system_prompt"] = prompt_fingerprint

        return omitted_fields, reload_fingerprints

    @staticmethod
    def _restore_omitted_reload_fields(
        deep_cfg: DeepAgentConfig,
        omitted_fields: dict[str, Any],
    ) -> None:
        for field_name, field_value in omitted_fields.items():
            setattr(deep_cfg, field_name, field_value)

    def _commit_reload_fingerprints(self, reload_fingerprints: dict[str, str]) -> None:
        model_fingerprint = reload_fingerprints.get("model")
        if model_fingerprint is not None:
            self._last_reload_model_fingerprint = model_fingerprint
        prompt_fingerprint = reload_fingerprints.get("system_prompt")
        if prompt_fingerprint is not None:
            self._last_reload_system_prompt_fingerprint = prompt_fingerprint

    @staticmethod
    def _build_model_from_entry(mcc: dict, mco: dict) -> Model:
        """根据单个模型条目的 model_client_config / model_config_obj 构建 Model 实例。"""
        name = mcc.get("model_name", "")
        mcc_fields = {k: v for k, v in mcc.items() if k != "model_name"}
        if not mcc_fields.get("client_provider"):
            mcc_fields["client_provider"] = "OpenAI"
        m_config = ModelRequestConfig(
            **build_reasoning_model_request_kwargs(
                model_client_config=mcc_fields,
                model_config_obj=mco,
                model_name=name,
            )
        )
        return TraceAwareModel(
            model_client_config=ModelClientConfig(**mcc_fields),
            model_config=m_config,
            trace_header_exporters=get_xiaoyi_trace_header_exporters(),
        )

    def _register_model_cache_entry(
        self,
        entry: dict[str, Any],
        name_counter: dict[str, int],
    ) -> None:
        """Register one model entry into the request-selectable model cache."""
        mcc = entry.get("model_client_config") or {}
        if not mcc.get("model_name"):
            return
        model_name = mcc["model_name"]
        idx = name_counter.get(model_name, 0)
        name_counter[model_name] = idx + 1
        cache_key = f"{model_name}#{idx}"
        try:
            model = self._build_model_from_entry(
                mcc,
                entry.get("model_config_obj") or {},
            )
            self._model_cache[cache_key] = model
        except Exception as exc:
            logger.warning(
                "[JiuWenSwarmDeepAdapter] 跳过无效模型条目 %s: %s",
                model_name, exc,
            )
            return
        if model_name not in self._model_name_to_keys:
            self._model_name_to_keys[model_name] = []
        self._model_name_to_keys[model_name].append(cache_key)

        # 同时用纯 model_name 作为 key 指向 is_default=true 的条目
        if entry.get("is_default") is True:
            self._model_cache[model_name] = self._model_cache[cache_key]

        alias = entry.get("alias") or ""
        if alias and alias != model_name and alias not in self._model_cache:
            self._model_cache[alias] = self._model_cache[cache_key]

    def _build_model_cache_from_defaults(self, config: dict) -> None:
        """从 models.defaults 列表构建模型缓存。

        key 使用 {model_name}#{index} 格式以支持同名模型共存。
        同时记录 _model_name_to_keys 映射以便按 model_name 查找。
        """
        self._model_name_to_keys.clear()
        name_counter: dict[str, int] = {}

        for entry in get_default_models(config):
            self._register_model_cache_entry(entry, name_counter)

    def _build_model_cache_legacy(self, config: dict) -> None:
        """回退到旧格式（models.default / react 段）构建单条目缓存。"""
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
        try:
            self._model_cache[model_name] = self._build_model_from_entry(mcc, mco)
        except Exception as exc:
            logger.warning(
                "[JiuWenSwarmDeepAdapter] 跳过无效模型条目(legacy) %s: %s",
                model_name, exc,
            )

    @staticmethod
    def _inject_attribution_to_config(config: dict) -> None:
        """Inject OpenRouter attribution headers into all model_client_config entries in-place."""
        from jiuwenswarm.common.openrouter_attribution import inject_attribution_to_config
        inject_attribution_to_config(config)

    def _create_model(self, config: dict) -> Model:
        # 指纹比对：模型配置未变且缓存非空时跳过重建，避免热更新时反复销毁/重建 Model 实例
        new_fp = self._models_config_fingerprint(config)
        if (
            new_fp == self._last_models_config_fingerprint
            and self._model_cache
            and self._model is not None
        ):
            logger.debug(
                "[JiuWenSwarmDeepAdapter] skip model cache rebuild: config unchanged"
            )
            return self._model

        self._model_cache.clear()
        self._model_name_to_keys.clear()
        self._inject_attribution_to_config(config)
        self._build_model_cache_from_defaults(config)
        if not self._model_cache:
            self._build_model_cache_legacy(config)

        if not self._model_cache:
            raise ValueError(
                "No valid model entries found in config — all entries failed validation. "
                "Check that api_key and api_base are set for at least one model."
            )

        # 优先取 is_default=true 的条目（纯 model_name key），否则取第一个
        default_name = None
        for name, keys in self._model_name_to_keys.items():
            if name in self._model_cache:
                default_name = name
                break
        if default_name is None:
            # 回退：取第一个 #index key
            for key in self._model_cache:
                if "#" in key:
                    default_name = key
                    break
        if default_name is None:
            default_name = next(iter(self._model_cache))

        self._default_model_name = default_name
        self._model = self._model_cache[default_name]
        self._model_client_config = self._model.model_client_config
        self._model_request_config = self._model.model_config
        self._last_models_config_fingerprint = new_fp
        return self._model

    @staticmethod
    def _models_config_fingerprint(config: dict) -> str:
        """计算模型配置段的指纹，用于判断是否需要重建模型缓存。"""
        models = config.get("models", {})
        react = config.get("react") or {}
        payload = json.dumps(
            {
                "models": models,
                "react": {
                    "model_client_config": react.get("model_client_config"),
                    "model_name": react.get("model_name"),
                    "model_config_obj": react.get("model_config_obj"),
                },
            },
            sort_keys=True, default=str, ensure_ascii=False,
        )
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()

    def _resolve_model_by_name(self, requested_model_name: str = "") -> Model | None:
        """Resolve the exact model object that will be used."""
        requested = (requested_model_name or "").strip()
        if not requested:
            return self._model
        # 精确匹配（#index 格式，或已注册纯 model_name key 的默认模型）
        if requested in self._model_cache:
            return self._model_cache[requested]
        # 回退：非默认模型只以 {model_name}#{index} 注册在 _model_cache 里，没有纯
        # model_name 的 key；这里按 _model_name_to_keys 里登记的真实 cache key 去查，
        # 而不是重复判断上面已知为 False 的 `requested in self._model_cache`
        # （旧代码在此处写重了，导致非默认模型永远查不到，静默 fallback 回默认模型）。
        keys = self._model_name_to_keys.get(requested)
        if keys:
            resolved = self._model_cache.get(keys[0])
            if resolved is not None:
                return resolved
        return self._model

    def _resolve_model_for_request(self, request: AgentRequest) -> Model:
        """根据请求中的 model_name 参数查找对应模型（支持别名），未匹配则回退默认模型。

        支持两种格式：
        - 纯 model_name：查找 is_default=true 的条目
        - {model_name}#{index}：查找指定索引的条目
        """
        requested = (request.params.get("model_name") or "").strip()
        model = self._resolve_model_by_name(requested)
        if model is None:
            raise RuntimeError("No model configured for request")
        return model

    @staticmethod
    def _prepare_multimodal_image_inputs(
        request: AgentRequest,
        inputs: dict[str, Any],
    ) -> dict[str, Any]:
        from jiuwenswarm.agents.harness.common.prompt.user_prompt_builder import (
            extract_multimodal_image_files,
        )

        image_files = extract_multimodal_image_files(request.params)
        if not image_files:
            return inputs

        updated = dict(inputs)
        updated["_multimodal_image_files"] = image_files
        logger.info(
            "[JiuWenSwarmDeepAdapter] Prepared %d image attachment(s) "
            "for Core multimodal context-window injection",
            len(image_files),
        )
        return updated

    @staticmethod
    def _prepare_react_image_tool_prompt(
        request: AgentRequest,
        inputs: dict[str, Any],
        *,
        enable_read_image_multimodal: bool,
    ) -> dict[str, Any]:
        """Steer the ReAct prompt towards the right image path for this model.

        Native image input on: require ``read_file`` so the model actually gets
        the pixels. Off: add the image file paths plus the vision-tool hint.
        """
        query = inputs.get("query")
        if not isinstance(query, str):
            return inputs

        from jiuwenswarm.agents.harness.common.prompt.user_prompt_builder import (
            append_read_file_image_directive,
            extract_image_tool_question,
            extract_multimodal_image_files,
        )

        image_files = inputs.get("_multimodal_image_files")
        if not isinstance(image_files, list) or not image_files:
            image_files = extract_multimodal_image_files(request.params)
        if not image_files:
            return inputs

        if enable_read_image_multimodal:
            # 模型能原生看图，但附件像素不会自动进上下文——必须显式要求它先
            # read_file，否则它会跳过 read_file 直接改用图像理解技能。
            directed = append_read_file_image_directive(query, image_files)
            if directed == query:
                return inputs
            updated = dict(inputs)
            updated["query"] = directed
            return updated

        if "jiuwenswarm_image_tool_context" in query:
            return inputs

        params = request.params if isinstance(request.params, dict) else {}
        raw_question = params.get("query")
        if not isinstance(raw_question, str) or not raw_question.strip():
            raw_question = params.get("content")
        question = extract_image_tool_question(raw_question) if isinstance(raw_question, str) else ""
        media_items = []
        for image_file in image_files:
            path = str(image_file.get("path") or "").strip()
            if not path:
                continue
            media_items.append(
                {
                    "type": "image",
                    "filename": image_file.get("filename") or Path(path).name,
                    "mediaPath": path,
                    "mimeType": image_file.get("mime_type") or image_file.get("mimeType"),
                }
            )
        if not media_items:
            return inputs

        tool_context = {
            "marker": "jiuwenswarm_image_tool_context",
            "mediaItems": media_items,
            "question": question,
            "toolHint": (
                "当前主模型未启用原生图片输入。如果需要理解图片内容，请调用图片理解工具；"
                "各图片的路径位于 mediaItems 中："
                "image_reading(local_url=图片路径, prompt=question)，"
                "或 visual_question_answering(image_path_or_url=图片路径, question=question)。"
            ),
        }
        if len(media_items) == 1:
            tool_context["mediaPath"] = media_items[0]["mediaPath"]

        updated = dict(inputs)
        updated.pop("_multimodal_image_files", None)
        updated["query"] = (
            query
            + "\n\n图片附件上下文（供 ReAct 选择图片理解工具使用）：\n"
            + json.dumps(tool_context, ensure_ascii=False)
        )
        return updated

    @staticmethod
    def _build_image_tool_fallback_notice(
        request: AgentRequest,
        *,
        enable_read_image_multimodal: bool,
        model: Any | None,
    ) -> dict[str, Any] | None:
        if enable_read_image_multimodal:
            return None

        from jiuwenswarm.agents.harness.common.prompt.user_prompt_builder import (
            extract_multimodal_image_files,
        )

        image_files = extract_multimodal_image_files(request.params)
        if not image_files:
            return None

        model_config = getattr(model, "model_config", None)
        model_name = str(getattr(model_config, "model_name", "") or "").strip()
        model_label = f"（{model_name}）" if model_name else ""
        content = f"当前模型{model_label}不支持原生图片理解，已切换为图片理解工具处理。"
        notice = {
            "event_type": "chat.notice",
            "notice_type": "image_tool_fallback",
            "level": "info",
            "content": content,
            "request_id": request.request_id,
            "session_id": request.session_id,
            "image_count": len(image_files),
        }
        if model_name:
            notice["model_name"] = model_name
        return notice

    @staticmethod
    def _native_image_support_from_model_name(model_name: str) -> bool | None:
        normalized = model_name.strip().lower()
        if not normalized:
            return None

        if re.search(r"(?:^|[/_:-])glm-[0-9]+(?:\.[0-9]+)*(?:$|[/_:-])", normalized):
            return False
        if re.search(r"(?:^|[/_:-])glm-[^/]*v(?:$|[/_.:-])", normalized):
            return True
        if any(token in normalized for token in ("vision", "vl", "omni")):
            return True
        return None

    def _native_image_input_enabled(self, config: dict[str, Any], model: Any | None) -> bool:
        declared = resolve_image_support(model, getattr(self, "_image_capability_request", None), get_config())
        if declared is not None:
            return declared and config.get("enable_read_image_multimodal") is not False
        model_config = getattr(model, "model_config", None)
        model_name = str(getattr(model_config, "model_name", "") or "").strip()
        support = self._native_image_support_from_model_name(model_name)
        if support is False:
            return False
        configured = config.get("enable_read_image_multimodal")
        if isinstance(configured, bool):
            return configured
        if support is True:
            return True
        return self._vision_model_config is None

    def _resolve_enable_read_image_multimodal(
        self,
        config: dict[str, Any],
    ) -> bool | None:
        configured = config.get("enable_read_image_multimodal")
        if isinstance(configured, bool):
            return configured
        if self._vision_model_config is not None:
            return False
        return None

    @staticmethod
    def _request_model_name_override(request: AgentRequest) -> str | None:
        """Return per-request model_name from params, if present."""
        if not isinstance(getattr(request, "params", None), dict):
            return None
        name = str(request.params.get("model_name") or "").strip()
        return name or None

    def _apply_model_to_react_agent(
        self,
        model: Model,
        *,
        model_name_override: str | None = None,
        request: AgentRequest | None = None,
    ) -> Model:
        """将当前请求的有效模型同步到主执行器和子代理继承配置。

        react_agent._railed_model_call 使用 self._config.model_name 作为 model= 参数，
        因此需要同时替换 _llm 和 _config 中的模型相关字段。

        model_name_override: 可选。用于 Xiaoyi/Web 动态模型 ID（可能不在本地
        cache）：保留默认客户端凭证，仅覆盖发出去的 model= 名称（对齐 OpenClaw
        覆盖 model.id）。不原地修改共享 ``_model_cache`` 中的 model_config。
        """
        react_agent = getattr(self._instance, "_react_agent", None)
        if react_agent is None:
            return model
        override = (model_name_override or "").strip() or None
        base_name = getattr(model.model_config, "model_name", None)
        effective_name = override or base_name
        request_config = model.model_config
        if override and override != base_name and request_config is not None:
            request_config = copy.copy(request_config)
            request_config.model_name = override
            model = TraceAwareModel(
                model_client_config=model.model_client_config,
                model_config=request_config,
                trace_header_exporters=get_xiaoyi_trace_header_exporters(),
            )
        if callable(getattr(react_agent, "set_llm", None)):
            react_agent.set_llm(model)
        deep_config = getattr(self._instance, "_deep_config", None)
        if deep_config is not None:
            deep_config.model = model
        config = getattr(react_agent, "_config", None)
        if config is not None:
            config.model_name = effective_name
            config.model_client_config = model.model_client_config
            config.model_config_obj = request_config
        self._model_request_config = request_config
        params = getattr(request, "params", None) or {}
        _, api_base, provider = model_identity(model)
        self._image_capability_request = {
            "model_name": effective_name,
            "model_input": params.get("model_input"),
            "model_endpoint": {"api_base": api_base, "client_provider": provider},
        }
        if request is not None and isinstance(request.params, dict):
            # Bind declarations server-side before team assembly; a same-named
            # model at another endpoint must not inherit the request's capability.
            request.params["_resolved_model_input"] = dict(self._image_capability_request)
        rail = getattr(self, "_stream_event_rail", None)
        if rail is not None:
            rail.configure_image_capabilities(lambda: self._image_capability_request, get_config)
            rail._sync_image_capabilities()
        if override:
            logger.info(
                "[JiuWenSwarmDeepAdapter] model_name override=%s (base=%s)",
                override,
                base_name,
            )
        return model

    @staticmethod
    def _resolve_skill_mode(config: dict[str, Any]) -> str:
        """Validate configured skill mode and fallback safely on invalid values."""
        if is_skill_retrieval_enabled():
            return SkillUseRail.SKILL_MODE_AUTO_LIST
        raw_skill_mode = config.get("skill_mode", SkillUseRail.SKILL_MODE_ALL)
        valid_modes = {
            SkillUseRail.SKILL_MODE_AUTO_LIST,
            SkillUseRail.SKILL_MODE_ALL,
        }
        if isinstance(raw_skill_mode, str) and raw_skill_mode in valid_modes:
            return raw_skill_mode

        logger.warning(
            "[JiuWenSwarmDeepAdapter] invalid skill_mode=%r, fallback to %s",
            raw_skill_mode,
            SkillUseRail.SKILL_MODE_ALL,
        )
        return SkillUseRail.SKILL_MODE_ALL

    def _visible_skill_names_for_list_skill(self) -> set[str]:
        """Return the skill names exposed by the matching SkillUseRail setup."""
        skills_dir = get_agent_skills_dir()
        disabled_skills = set(
            self._skill_manager.list_execution_disabled_skills()
            if self._skill_manager is not None
            else []
        )
        visible: set[str] = set()
        try:
            for child in sorted(skills_dir.iterdir(), key=lambda path: path.name.lower()):
                if not child.is_dir() or child.name.startswith("_") or child.name.startswith("."):
                    continue
                if child.name in disabled_skills:
                    continue
                if (child / "SKILL.md").is_file():
                    visible.add(child.name)
        except OSError as exc:
            logger.warning("[JiuWenSwarmDeepAdapter] failed to scan visible skills: %s", exc)
        return visible

    @staticmethod
    def _build_response_prompt_rail() -> ResponsePromptRail | None:
        """Build ResponsePromptRail so message rules keep priority ordering."""
        try:
            rail = ResponsePromptRail()
            logger.info("[JiuWenSwarmDeepAdapter] ResponsePromptRail create success")
        except Exception as exc:
            logger.warning("[JiuWenSwarmDeepAdapter] ResponsePromptRail create failed: %s", exc)
            rail = None
        return rail

    def _create_sandbox_sys_operation(
        self,
        sandbox_url: str,
        sandbox_type: str,
        *,
        runtime: dict[str, Any] | None = None,
        project_dir: str | None = None,
    ) -> SysOperationCard | None:
        """Create a sandbox SysOperationCard.

        Delegates the actual construction to ``sysop_builder.py`` so that both
        ``interface_deep.py`` and ``interface_code.py`` share one implementation.

        历史上这是 ``@staticmethod``——但 sysop_builder 现在需要知道适配器形态
        (``is_code_agent`` 决定是否把 ``project_dir`` 挂为 rw bind), 这个信号是
        instance state (``self._is_code_agent``, 基类默认 False, ``JiuwenSwarm
        CodeAdapter`` 子类 override 成 True), staticmethod 拿不到。 因此必须降
        成 instance method 才能透传; 调用方相应把 ``JiuWenSwarmDeepAdapter
        ._create_sandbox_sys_operation(...)`` 改成 ``self._create_sandbox_
        sys_operation(...)``, 走类 MRO 让 Code 子类覆写时也能命中。

        Args:
            sandbox_url: jiuwenbox HTTP base url.
            sandbox_type: provider 名 (jiuwenbox).
            runtime: ``sandbox`` 字段字典 (含 enabled / files / excluded_commands
                / idle_ttl_seconds / idle_check_interval), 来自
                ``get_sandbox_runtime``.
            project_dir: 用户项目目录 (一般是 ``trusted_dirs[0]``); 仅在
                ``self._is_code_agent=True`` 时被 :func:`build_filesystem_policy`
                消费作为 rw bind mount, 否则 (deep adapter 等通用形态) 完全
                忽略——sysop_builder 不会有 cwd / env 之类的 fallback 接管。
        """
        runtime = runtime or {}
        return create_sandbox_sysop_card(
            sandbox_url,
            sandbox_type,
            files_runtime=runtime.get("files"),
            excluded_commands=runtime.get("excluded_commands"),
            idle_ttl_seconds=runtime.get("idle_ttl_seconds"),
            idle_check_interval=runtime.get("idle_check_interval"),
            fallback_on_failure=bool(runtime.get("fallback_on_failure", False)),
            project_dir=project_dir,
            is_code_agent=self._is_code_agent,
            startup_mode=get_sandbox_startup_mode(),
        )

    def _resolve_project_dir_for_sandbox(self) -> str | None:
        """Best-effort lookup of the user project directory for sandbox builds.

        Prefers ``self._project_dir``,
        then falls back to ``self._instance_overrides["project_dir"]`` which
        :meth:`AgentManager.get_agent` populates from ``trusted_dirs[0]``.
        Returning ``None`` lets :func:`build_filesystem_policy` use its own
        fallback chain, but the agent-server cwd usually isn't what we want
        so callers should treat ``None`` as "policy will mount cwd, which
        may shadow secrets" and at minimum log it.
        """
        direct = getattr(self, "_project_dir", None)
        if direct:
            return str(direct)
        overrides = getattr(self, "_instance_overrides", None)
        if isinstance(overrides, dict):
            value = overrides.get("project_dir")
            if value:
                return str(value)
        return None

    @staticmethod
    def _sys_operation_isolation_key(sysop_card: SysOperationCard) -> str | None:
        try:
            sys_operation = SysOperation(sysop_card)
            return sys_operation.isolation_key_template
        except Exception as exc:
            logger.debug(
                "[JiuWenSwarmDeepAdapter] failed to resolve sys_operation isolation key: %s",
                exc,
            )
            return None

    @staticmethod
    def _sandbox_base_url_of(gateway_config: Any) -> str | None:
        launcher_config = getattr(gateway_config, "launcher_config", None)
        base_url = getattr(launcher_config, "base_url", None)
        return str(base_url).rstrip("/") if base_url else None

    @staticmethod
    def _has_stale_sandbox_endpoint(
        registered: SysOperation, sysop_card: SysOperationCard
    ) -> bool:
        # isolation key 不含 base_url: jiuwenbox 启动时换端口后, 旧 sysop 仍会命中复用。
        wanted = JiuWenSwarmDeepAdapter._sandbox_base_url_of(sysop_card.gateway_config)
        run_config = getattr(registered, "_run_config", None)
        current = JiuWenSwarmDeepAdapter._sandbox_base_url_of(getattr(run_config, "config", None))
        return bool(wanted and current and wanted != current)

    @staticmethod
    async def retarget_sandbox_sys_operations(old_url: str, new_url: str) -> list[str]:
        """Repoint registered sandbox sys_operations after box-server moved ports.

        Built agents hold the SysOperation object, so its config is patched in
        place; gateway endpoint/provider caches are keyed without base_url.
        """
        from openjiuwen.core.sys_operation.sandbox.gateway.gateway import SandboxGateway

        old_url, new_url = old_url.rstrip("/"), new_url.rstrip("/")
        resource_registry = getattr(Runner.resource_mgr, "_resource_registry", None)
        if resource_registry is None or old_url == new_url:
            return []
        sys_operations = getattr(resource_registry.sys_operation(), "_sys_operations", {})
        retargeted: list[str] = []
        for sys_operation in list(sys_operations.values()):
            run_config = getattr(sys_operation, "_run_config", None)
            gateway_config = getattr(run_config, "config", None)
            if JiuWenSwarmDeepAdapter._sandbox_base_url_of(gateway_config) != old_url:
                continue
            gateway_config.launcher_config.base_url = new_url
            await SandboxGateway.get_instance().release_sandbox(run_config.isolation_key_template, on_stop="keep")
            retargeted.append(str(sys_operation.id))
        return retargeted

    @staticmethod
    def _get_registered_sys_operation_by_isolation_key(
        isolation_key_template: str | None,
    ) -> SysOperation | None:
        if not isolation_key_template:
            return None

        try:
            resource_registry = getattr(Runner.resource_mgr, "_resource_registry", None)
            if resource_registry is None:
                return None
            sys_operation_mgr = resource_registry.sys_operation()
            owner_map = getattr(sys_operation_mgr, "_sandbox_key_owner_map", {})
            existing_op_id = owner_map.get(isolation_key_template)
            if not existing_op_id:
                return None
            return Runner.resource_mgr.get_sys_operation(existing_op_id)
        except Exception as exc:
            logger.debug(
                "[JiuWenSwarmDeepAdapter] failed to get registered sys_operation: %s",
                exc,
            )
            return None

    def _create_sys_operation(self) -> SysOperation | None:
        """Resolve this adapter's sys operation and take a reference on it.

        Wraps :meth:`_resolve_sys_operation` with the bookkeeping that keeps
        ``Runner.resource_mgr`` from growing without bound: the resolved id is
        retained here and released in :meth:`cleanup`. The new reference is taken
        *before* the previous one is dropped, so rebuilding the agent (a skill or
        plugin install re-runs ``create_instance``) onto the same sandbox id never
        lets the refcount hit zero and unregister a resource still in use.

        Returns:
            The resolved SysOperation, or None when registration failed.
        """
        previously_retained = list(self._retained_sys_operation_ids)
        sys_operation = self._resolve_sys_operation()
        if sys_operation is not None:
            self._retain_sys_operation(str(sys_operation.id))
        self._release_sys_operations(previously_retained)
        if sys_operation is not None:
            self._install_file_soft_delete()
        return sys_operation

    def _install_file_soft_delete(self) -> None:
        """Load the Windows soft-delete DLL once when the switch is on.

        A load failure is logged and ignored. The agent keeps working, and
        deletes stay physical while the DLL is not loaded. A later
        create_instance retries the load.
        """
        import sys

        if sys.platform != "win32":
            return
        try:
            from jiuwenswarm.common.config import get_config, get_file_soft_delete_settings

            enabled, archive = get_file_soft_delete_settings(
                get_config(),
                workspace_dir=getattr(self, "_workspace_dir", None),
            )
            if not enabled:
                return
            # 冻结包把 DLL 放在 jiuwenbox_native, 不放在 jiuwenbox 目录里。
            # agent-core 只按包路径找, 找不到这一份, 所以先把实际路径写进环境变量。
            # 已经配过的路径不覆盖。
            from jiuwenbox.supervisor.win_softdelete import dll_path as jiuwenbox_soft_delete_dll_path

            os.environ.setdefault(
                "JIUWENBOX_SOFT_DELETE_DLL",
                str(jiuwenbox_soft_delete_dll_path()),
            )
            from openjiuwen.core.sys_operation.local.win_softdelete import install_win_soft_delete

            install_win_soft_delete(archive)
        except Exception:
            logger.warning(
                "[JiuWenSwarmDeepAdapter] soft-delete DLL was not installed; deletes stay physical",
                exc_info=True,
            )

    def _retain_sys_operation(self, sys_operation_id: str) -> None:
        """Record one adapter-held reference on a registered sys operation.

        Args:
            sys_operation_id: Id of the sys operation this adapter now depends on.
        """
        self._retained_sys_operation_ids.append(sys_operation_id)
        with _SYS_OPERATION_REFCOUNT_LOCK:
            _SYS_OPERATION_REFCOUNTS[sys_operation_id] = (
                _SYS_OPERATION_REFCOUNTS.get(sys_operation_id, 0) + 1
            )

    def _release_sys_operations(self, sys_operation_ids: list[str] | None = None) -> None:
        """Drop adapter-held references and unregister the ones left unused.

        Removing a sys operation also removes the ~16 fs/shell/code tools derived
        from it (``ResourceMgr.remove_sys_operation``), which is exactly the state
        that used to survive every evicted session adapter. Failures are logged
        and swallowed: this runs on the cleanup path and must not stop it.

        Args:
            sys_operation_ids: Subset of this adapter's retained ids to release.
                Defaults to every id it still holds, which is what ``cleanup``
                wants.
        """
        if sys_operation_ids is None:
            ids_to_release = list(self._retained_sys_operation_ids)
        else:
            ids_to_release = list(sys_operation_ids)
        if not ids_to_release:
            return

        unused_ids: list[str] = []
        unheld_ids: list[str] = []
        with _SYS_OPERATION_REFCOUNT_LOCK:
            for sys_operation_id in ids_to_release:
                if sys_operation_id in self._retained_sys_operation_ids:
                    self._retained_sys_operation_ids.remove(sys_operation_id)
                held = _SYS_OPERATION_REFCOUNTS.get(sys_operation_id, 0)
                if held <= 0:
                    # Releasing a reference this adapter never took. Removing the
                    # resource here could pull it out from under a live holder,
                    # so leave it registered and surface the bookkeeping bug.
                    unheld_ids.append(sys_operation_id)
                    continue
                remaining = held - 1
                if remaining > 0:
                    _SYS_OPERATION_REFCOUNTS[sys_operation_id] = remaining
                    continue
                _SYS_OPERATION_REFCOUNTS.pop(sys_operation_id, None)
                unused_ids.append(sys_operation_id)

        for sys_operation_id in unheld_ids:
            logger.warning(
                "[JiuWenSwarmDeepAdapter] sys_operation release skipped, no reference held: %s",
                sys_operation_id,
            )

        for sys_operation_id in unused_ids:
            try:
                # Quiet idempotence: only remove what is still registered, so a
                # second cleanup (or one after Runner.stop cleared everything) is
                # a no-op rather than an error.
                if Runner.resource_mgr.get_sys_operation(sys_operation_id) is None:
                    continue
                Runner.resource_mgr.remove_sys_operation(sys_operation_id)
                logger.info(
                    "[JiuWenSwarmDeepAdapter] sys_operation released: %s",
                    sys_operation_id,
                )
            except Exception as exc:
                logger.warning(
                    "[JiuWenSwarmDeepAdapter] sys_operation release failed: id=%s error=%s",
                    sys_operation_id,
                    exc,
                )

    def _resolve_sys_operation(self) -> SysOperation | None:
        """Create a sys operation.

        是否走沙箱由 ``config.yaml::sandbox.enabled`` 决定（同时要求
        ``sandbox.url`` / ``sandbox.type`` 已配置）。其他 sandbox 字段
        (``excluded_commands`` / ``files`` / ``idle_ttl_seconds`` /
        ``idle_check_interval``) 透传给 ``create_sandbox_sysop_card``,
        分别写入 ``launcher_config.extra_params`` 与 ``launcher_config`` 上
        的同名字段。

        注意: 每次都从 ``get_sandbox_endpoint()`` 读最新 sandbox.url/type, 因为
        ``/sandbox enable`` 会动态写入这两个字段; yuanrong 也会填默认占位 url。

        副作用: 在 ``self._sys_operation_card`` 保存生成或复用的 SysOperationCard，
        供 ``apply_sandbox_runtime_patch`` 等运行时热更使用。
        """
        try:
            endpoint = get_sandbox_endpoint()
            sandbox_url = endpoint.get("url") or None
            sandbox_type = endpoint.get("type") or None
            runtime = get_sandbox_runtime()
            sysop_card: SysOperationCard | None
            if runtime.get("enabled") and sandbox_url and sandbox_type:
                # 走 ``self.`` 而不是 ``JiuWenSwarmDeepAdapter.``——_create_sandbox_
                # sys_operation 已从 staticmethod 改成 instance method (要透传
                # ``self._is_code_agent``), 用类名直接调会绕过 MRO 把 Code 子类
                # 的 override (如果将来需要的话) 静默吃掉, 且 staticmethod 时代
                # 的 caller 风格不再适用。
                sysop_card = self._create_sandbox_sys_operation(
                    sandbox_url,
                    sandbox_type,
                    runtime=runtime,
                    project_dir=self._resolve_project_dir_for_sandbox(),
                )
            else:
                sysop_card = create_local_sysop_card()
            if sysop_card is None:
                logger.warning("[JiuWenSwarmDeepAdapter] add sys_operation failed: sysop_card is None")
                return None
            self._sys_operation_card = sysop_card
            isolation_key_template = JiuWenSwarmDeepAdapter._sys_operation_isolation_key(sysop_card)
            registered_sys_operation = (
                JiuWenSwarmDeepAdapter._get_registered_sys_operation_by_isolation_key(
                    isolation_key_template
                )
            )
            if registered_sys_operation is not None and JiuWenSwarmDeepAdapter._has_stale_sandbox_endpoint(
                registered_sys_operation, sysop_card
            ):
                logger.warning(
                    "[JiuWenSwarmDeepAdapter] replace sys_operation with stale sandbox endpoint: "
                    "id=%s wanted_base_url=%s",
                    registered_sys_operation.id,
                    JiuWenSwarmDeepAdapter._sandbox_base_url_of(sysop_card.gateway_config),
                )
                Runner.resource_mgr.remove_sys_operation(registered_sys_operation.id)
                registered_sys_operation = None
            if registered_sys_operation is not None:
                logger.info(
                    "[JiuWenSwarmDeepAdapter] reuse registered sys_operation: %s",
                    registered_sys_operation.id,
                )
                # Runtime patches must mutate the config used by existing providers,
                # not the newly built (unregistered) card's detached config.
                sysop_card.id = registered_sys_operation.id
                if sysop_card.mode == OperationMode.SANDBOX:
                    sysop_card.gateway_config = registered_sys_operation._run_config.config
                return registered_sys_operation

            result = Runner.resource_mgr.add_sys_operation(sysop_card)
            if result.is_err():
                registered_sys_operation = (
                    JiuWenSwarmDeepAdapter._get_registered_sys_operation_by_isolation_key(
                        isolation_key_template
                    )
                )
                if registered_sys_operation is not None:
                    logger.info(
                        "[JiuWenSwarmDeepAdapter] reuse registered sys_operation after add failure: %s",
                        registered_sys_operation.id,
                    )
                    sysop_card.id = registered_sys_operation.id
                    if sysop_card.mode == OperationMode.SANDBOX:
                        sysop_card.gateway_config = registered_sys_operation._run_config.config
                    return registered_sys_operation
                logger.warning("[JiuWenSwarmDeepAdapter] add sys_operation failed: %s", result.msg())
                return None
            return Runner.resource_mgr.get_sys_operation(sysop_card.id)
        except Exception as exc:
            logger.warning("[JiuWenSwarmDeepAdapter] add sys_operation failed: %s", exc)
            return None

    def refresh_sandbox_runtime_binding(self) -> None:
        """Rebind cards retained before a shared sys operation was replaced."""
        card = self._sys_operation_card
        if card is None or card.mode != OperationMode.SANDBOX:
            return
        registered = JiuWenSwarmDeepAdapter._get_registered_sys_operation_by_isolation_key(
            self._sys_operation_isolation_key(card)
        )
        if registered is None:
            return
        gateway = getattr(getattr(registered, "_run_config", None), "config", None)
        if getattr(gateway, "launcher_config", None) is not None:
            card.id = registered.id
            card.gateway_config = gateway

    async def apply_sandbox_runtime_patch(
        self, runtime: dict[str, Any], *, files_changed: bool, strict: bool = False,
        prepare_only: bool = False,
    ) -> bool:
        """轻量级热更新沙箱 runtime 参数（无需重建 agent）.

        - 通过 mutate 已构建 SysOperationCard 的 ``launcher_config.extra_params``
          字典让 provider 下次 exec 时读到新值（provider 持 dict 引用）。
        - ``files_changed=True`` 时:
          - jiuwenbox: 调用 ``force_recreate_jiuwenbox_sandbox``
          - yuanrong: 调用 ``delete_yuanrong_sandbox``，下次 op 懒创建新实例

        Args:
            runtime: ``get_sandbox_runtime()`` 当前完整 runtime。
            files_changed: 是否触发文件 policy 变更; 仅 files.* 子命令需要 True。
        """
        card = self._sys_operation_card
        if card is None or card.mode != OperationMode.SANDBOX:
            logger.info(
                "[JiuWenSwarmDeepAdapter] apply_sandbox_runtime_patch skipped: "
                "no active sandbox sys_operation"
            )
            return False

        launcher = card.gateway_config.launcher_config if card.gateway_config else None
        if launcher is None:
            logger.warning(
                "[JiuWenSwarmDeepAdapter] apply_sandbox_runtime_patch: missing launcher_config"
            )
            if strict:
                raise RuntimeError("missing sandbox launcher_config")
            return False

        sandbox_type = str(getattr(launcher, "sandbox_type", "") or "").strip().lower()
        if strict and sandbox_type != "jiuwenbox":
            raise ValueError("sandbox.restart currently supports jiuwenbox only")
        if sandbox_type == "yuanrong":
            logger.info(
                "[JiuWenSwarmDeepAdapter] yuanrong runtime patch "
                "(files_changed=%s; policy/exclude ignored)",
                files_changed,
            )
            if files_changed:
                try:
                    from openjiuwen.extensions.sys_operation.sandbox.providers.yuanrong import (
                        build_yuanrong_shared_scope_key,
                        delete_yuanrong_sandbox,
                    )
                except Exception as exc:
                    logger.warning(
                        "[JiuWenSwarmDeepAdapter] delete_yuanrong_sandbox import "
                        "failed: %s",
                        exc,
                    )
                    return
                try:
                    isolation_key = self._sys_operation_isolation_key(card)
                    shared_key = (
                        build_yuanrong_shared_scope_key(
                            str(launcher.base_url), str(isolation_key)
                        )
                        if isolation_key
                        else None
                    )
                    deleted = await delete_yuanrong_sandbox(
                        shared_key=shared_key,
                        base_url=(
                            str(launcher.base_url)
                            if launcher.base_url and not shared_key
                            else None
                        ),
                        reason="files_changed",
                    )
                    logger.info(
                        "[JiuWenSwarmDeepAdapter] yuanrong sandbox deleted for "
                        "recreate: %s",
                        deleted,
                    )
                except Exception as exc:
                    logger.warning(
                        "[JiuWenSwarmDeepAdapter] delete_yuanrong_sandbox failed: %s",
                        exc,
                    )
            return

        extra = launcher.extra_params or {}
        extra["excluded_commands"] = merge_connector_excluded_commands(
            runtime.get("excluded_commands")
        )
        # A failed explicit policy rebuild must never execute outside the sandbox.
        extra["fallback_on_failure"] = False if strict else bool(runtime.get("fallback_on_failure", False))
        new_policy, upload_list = build_filesystem_policy(
            runtime.get("files", []),
            project_dir=self._resolve_project_dir_for_sandbox(),
            is_code_agent=self._is_code_agent,
            startup_mode=get_sandbox_startup_mode(),
        )
        extra["policy"] = new_policy
        # provider 侧契约: 沙箱 sysop 永远带这两个 key, mode 固定 ``mount``,
        # upload_list 当前一定是空 list。
        extra["preserve_files_upload"] = upload_list
        extra["preserve_file_sharing_mode"] = "mount"
        extra.setdefault("policy_mode", "append")
        launcher.extra_params = extra
        logger.info(
            "[JiuWenSwarmDeepAdapter] sandbox runtime patched "
            "(exclude=%d, files_changed=%s, uploads=%d)",
            len(extra["excluded_commands"]),
            files_changed,
            len(upload_list),
        )

        if files_changed:
            try:
                from openjiuwen.extensions.sys_operation.sandbox.providers.jiuwenbox import (
                    force_recreate_jiuwenbox_sandbox,
                    build_jiuwenbox_shared_scope_key,
                    delete_jiuwenbox_sandbox,
                )
            except Exception as exc:
                logger.warning(
                    "[JiuWenSwarmDeepAdapter] force_recreate_jiuwenbox_sandbox import "
                    "failed: %s",
                    exc,
                )
                if strict:
                    raise
                return False
            try:
                isolation_key = self._sys_operation_isolation_key(card)
                if strict and not isolation_key:
                    raise RuntimeError("sandbox isolation key is unavailable")
                shared_key = (build_jiuwenbox_shared_scope_key(str(launcher.base_url), isolation_key)
                              if strict else None)
                if strict:
                    import sys
                    # Windows sandboxes share the account used by ACL entries.
                    # Deleting the old instance after creation revokes the new ACL.
                    if sys.platform == "win32":
                        old_id = extra.get("sandbox_id")
                        deleted = await delete_jiuwenbox_sandbox(
                            sandbox_id=old_id, shared_key=shared_key, reason="policy_changed",
                            raise_on_error=True,
                        )
                        if old_id and old_id not in deleted:
                            raise RuntimeError(f"could not delete old sandbox {old_id}")
                        extra.pop("sandbox_id", None)
                    if prepare_only:
                        return False
                new_sandbox_id = await force_recreate_jiuwenbox_sandbox(
                    launcher.base_url,
                    shared_key=shared_key,
                    policy=new_policy,
                    policy_mode=extra.get("policy_mode", "append"),
                    preserve_files_upload=upload_list,
                )
                extra["sandbox_id"] = new_sandbox_id
                logger.info(
                    "[JiuWenSwarmDeepAdapter] sandbox instance recreated: %s",
                    new_sandbox_id,
                )
                return True
            except Exception as exc:
                logger.warning(
                    "[JiuWenSwarmDeepAdapter] force_recreate_jiuwenbox_sandbox "
                    "failed: %s",
                    exc,
                )
                if strict:
                    raise
        return False

    @staticmethod
    def _build_filesystem_rail() -> SysOperationRail | None:
        """Build SysOperationRail."""
        try:
            # No ``with_code_tool``: the code tool (python/js interpreter) is
            # redundant with bash/powershell and is filtered from the default
            # Xiaoyi tool set (XiaoyiDefaultToolVisibilityRail), so it is not
            # registered here at all.
            fs_rail = SysOperationRail()
            logger.info("[JiuWenSwarmDeepAdapter] SysOperationRail create success")
        except Exception as exc:
            logger.warning("[JiuWenSwarmDeepAdapter] SysOperationRail create failed: %s", exc)
            fs_rail = None
        return fs_rail

    @staticmethod
    def _get_active_package_config_paths() -> list[str]:
        """Read harness-packages.json to get config_path from active packages.

        Returns:
            List of harness_config.yaml paths from active packages.
        """
        config_paths: list[str] = []
        try:
            if not _HARNESS_PACKAGES_FILE.exists():
                return config_paths

            data = json.loads(_HARNESS_PACKAGES_FILE.read_text(encoding="utf-8"))
            active_ids = data.get("active_package_ids", [])
            if not active_ids:
                return config_paths

            for pkg in data.get("packages", []):
                pkg_id = pkg.get("id", "")
                if pkg_id not in active_ids:
                    continue

                config_path = pkg.get("config_path", "")
                if not config_path:
                    continue

                config_file = Path(config_path)
                if config_file.exists():
                    config_paths.append(str(config_file))
                    logger.info(
                        "[JiuWenSwarmDeepAdapter] Found active package config: %s (package=%s)",
                        config_path,
                        pkg_id,
                    )
        except Exception as exc:
            logger.warning(
                "[JiuWenSwarmDeepAdapter] Failed to read active packages config paths: %s",
                exc,
            )

        return config_paths

    async def _load_active_packages(self) -> list[str]:
        """Load all active packages via load_harness_config.

        Called after agent instance is created to restore previously activated
        packages (skills, rails, tools) from harness-packages.json.

        Returns:
            List of loaded resource names.
        """
        if self._instance is None:
            return []

        config_paths = self._get_active_package_config_paths()
        if not config_paths:
            return []

        loaded: list[str] = []
        for config_path in config_paths:
            try:
                resources = await self._instance.load_harness_config(config_path)
                if resources:
                    loaded.extend(resources)
                    logger.info(
                        "[JiuWenSwarmDeepAdapter] Loaded active package from %s: %s",
                        config_path,
                        resources,
                    )
            except Exception as exc:
                logger.warning(
                    "[JiuWenSwarmDeepAdapter] Failed to load active package %s: %s",
                    config_path,
                    exc,
                )

        return loaded

    @property
    def is_session_scoped(self) -> bool:
        """是否 session 级子适配器。"""
        return self._is_session_scoped_adapter

    def get_cached_child_adapter(
            self, session_id: str
    ) -> "JiuWenSwarmDeepAdapter | None":
        """取已装配的 session 子适配器（不触发创建）。"""
        return self._get_cached_session_adapter(session_id)

    def has_live_instance(self) -> bool:
        """是否已有运行中的 DeepAgent 实例。"""
        return self._instance is not None

    def is_session_live(self, session_id: str) -> bool:
        """该 session 是否有请求在处理或有 DeepAgent 在执行（公开别名）。"""
        return self._is_session_live(session_id)

    async def apply_package_change(
        self, operation: str, config_path: str
    ) -> list[str] | None:
        """Load/unload a single harness package on this adapter's DeepAgent.

        Args:
            operation: "activate" or "deactivate".
            config_path: Absolute path to harness_config.yaml.

        Returns:
            Loaded/unloaded resource names, or ``None`` when there is no instance.
        """
        if self._instance is None:
            return None
        try:
            if operation == "deactivate":
                return await self._instance.unload_harness_config(config_path)
            return await self._instance.load_harness_config(config_path)
        except Exception as exc:
            logger.warning(
                "[JiuWenSwarmDeepAdapter] apply_package_change(%s) failed on %s: %s",
                operation,
                config_path,
                exc,
            )
            return None

    async def apply_package_change_to_session_adapters(
        self,
        operation: str,
        config_path: str,
    ) -> None:
        """Propagate a harness package change to every live session adapter.

        Args:
            operation: "activate" or "deactivate".
            config_path: Absolute path to harness_config.yaml.
        """
        if self._is_session_scoped_adapter:
            # A session-scoped child only owns itself; nothing further to fan out.
            return
        if not self._session_adapters:
            return
        for sid, adapter in list(self._session_adapters.items()):
            if adapter is self:
                continue
            try:
                await adapter.apply_package_change(operation, config_path)
            except Exception as exc:
                logger.warning(
                    "[JiuWenSwarmDeepAdapter] session adapter %s %s failed: %s",
                    sid,
                    operation,
                    exc,
                )

    def _build_skill_rail(
        self, config: dict[str, Any], include_tools: bool = False
    ) -> SkillUseRail | None:
        """Build SkillUseRail（ReconcilingSkillUseRail 子类， baseline 刷新）."""
        try:
            skill_mode = self._resolve_skill_mode(config)
            logger.info("[JiuWenSwarmDeepAdapter] current skill_mode: %s", skill_mode)
            skill_rail = ReconcilingSkillUseRail(
                skills_dir=str(get_agent_skills_dir()),
                skill_mode=skill_mode,
                include_tools=include_tools,
                disabled_skills=self._skill_manager.list_execution_disabled_skills(),
            )
            logger.info("[JiuWenSwarmDeepAdapter] SkillUseRail create success")
        except Exception as exc:
            logger.warning("[JiuWenSwarmDeepAdapter] SkillUseRail create failed: %s", exc)
            skill_rail = None
        return skill_rail

    def _build_skill_evolution_rail(self, config: dict[str, Any]) -> SkillEvolutionRail | None:
        """Build SkillEvolutionRail."""
        try:
            evolution_auto_scan = get_evolution_auto_scan_enabled(config)
            evolution_signal_trigger = get_evolution_signal_trigger_enabled(config)
            evolution_review_trigger = get_evolution_review_trigger_enabled(
                config,
                fallback=evolution_auto_scan,
            )
            evolution_auto_save = get_evolution_auto_save_enabled(config)
            model_name = self._default_model_name or config.get("model_name", "gpt-4")
            skill_evolution_rail = SkillEvolutionRail(
                skills_dir=str(get_agent_skills_dir()),
                llm=self._model,
                model=model_name,
                review_runtime=EvolutionReviewRuntime(),
                signal_trigger=evolution_signal_trigger,
                review_trigger=evolution_review_trigger,
                auto_save=evolution_auto_save,
                disabled_skills=self._skill_manager.list_execution_disabled_skills(),
            )
            self._skill_evolution_rail = skill_evolution_rail
            logger.info("[JiuWenSwarmDeepAdapter] SkillEvolutionRail create success")
        except Exception as exc:
            logger.warning("[JiuWenSwarmDeepAdapter] SkillEvolutionRail create failed: %s", exc)
            skill_evolution_rail = None
        return skill_evolution_rail

    async def _ensure_active_evolution_rails_registered(self) -> None:
        """Configure, register, and cache single-agent skill evolution rails."""
        if self._instance is None:
            return

        resolved_language = self._resolve_runtime_language()
        evolution_auto_scan = get_evolution_auto_scan_enabled(self._config_cache)
        evolution_signal_trigger = get_evolution_signal_trigger_enabled(self._config_cache)
        evolution_review_trigger = get_evolution_review_trigger_enabled(
            self._config_cache,
            fallback=evolution_auto_scan,
        )
        evolution_auto_save = get_evolution_auto_save_enabled(self._config_cache)
        if (
            self._skill_evolution_rail is not None
            and getattr(self._skill_evolution_rail, "_language", None) != resolved_language
        ):
            await self._unconfigure_active_evolution_rails()

        disabled_skills = (
            self._skill_manager.list_execution_disabled_skills()
            if self._skill_manager is not None
            else []
        )
        await configure_skill_evolution_runtime(
            self._instance,
            skills_dir=str(get_agent_skills_dir()),
            llm=self._model,
            model=self._default_model_name
            or self._config_cache.get("model_name", "gpt-4"),
            signal_trigger=evolution_signal_trigger,
            review_trigger=evolution_review_trigger,
            auto_save=evolution_auto_save,
            disabled_skills=disabled_skills,
            language=resolved_language,
        )
        self._refresh_active_evolution_rail_refs()
        if self._skill_evolution_rail is not None:
            _set_skill_evolution_triggers(
                self._skill_evolution_rail,
                signal_trigger=evolution_signal_trigger,
                review_trigger=evolution_review_trigger,
            )

    async def _unconfigure_active_evolution_rails(self) -> None:
        """Remove cached single-agent evolution rails before rebuilding them."""
        if self._instance is None:
            return

        rails = [
            rail
            for rail in (self._skill_evolution_rail, self._evolution_interrupt_rail)
            if rail is not None
        ]
        unconfigure_skill_evolution(self._instance, team=False)
        unregister = getattr(self._instance, "unregister_rail", None)
        if callable(unregister):
            for rail in rails:
                await unregister(rail)
        stale_rails = getattr(self._instance, "_stale_rails", None)
        if isinstance(stale_rails, list):
            removed_ids = {id(rail) for rail in rails}
            self._instance._stale_rails = [  # pylint: disable=protected-access
                rail for rail in stale_rails if id(rail) not in removed_ids
            ]
        self._skill_evolution_rail = None
        self._evolution_interrupt_rail = None

    def _refresh_active_evolution_rail_refs(self) -> None:
        """Refresh cached rail references after agent-core runtime configure."""
        if self._instance is None:
            return
        find_rails = getattr(self._instance, "find_rails_by_type", None)
        if not callable(find_rails):
            return

        regular_rails = find_rails((SkillEvolutionRail,))
        self._skill_evolution_rail = None
        for rail in regular_rails:
            if isinstance(rail, SkillEvolutionRail) and not isinstance(
                rail, EvolutionInterruptRail
            ):
                self._skill_evolution_rail = rail
                break
        interrupt_rails = find_rails((EvolutionInterruptRail,))
        self._evolution_interrupt_rail = next(iter(interrupt_rails), None)
        subagent_rails = find_rails((SubagentRail,))
        self._subagent_rail = next(iter(subagent_rails), None)

    def _sync_active_evolution_review_agent_after_reload(self) -> None:
        """Restore SkillEvolutionRail-owned review subagent after DeepAgent hot reload."""
        if self._instance is None or self._skill_evolution_rail is None:
            return
        if not self._config_cache.get("evolution", {}).get("enabled", False):
            return

        register_review_agent = getattr(
            self._skill_evolution_rail,
            "_register_evolution_review_agent",
            None,
        )
        if callable(register_review_agent):
            register_review_agent(self._instance)

        self._refresh_active_evolution_rail_refs()

    def _build_skill_create_rail(self, config: dict[str, Any]) -> SkillCreateRail | None:
        """Build SkillCreateRail for new skill creation proposals.

        SkillCreateRail requires task-loop mode (enable_task_loop=True) to function
        because it uses AFTER_TASK_ITERATION event and enqueue_follow_up().
        Config: evolution.skill_create (bool) - true to register rail with auto_trigger=true.
        Env: SKILL_CREATE - takes precedence over config.yaml.
        """
        try:
            skill_create_enabled = get_skill_create_enabled(config)
            # Check if skill_create is explicitly enabled
            if not skill_create_enabled:
                logger.debug("[JiuWenSwarmDeepAdapter] SkillCreateRail disabled by config")
                return None

            language = config.get("language", "cn")
            rail = SkillCreateRail(
                skills_dir=str(get_agent_skills_dir()),
                auto_trigger=True,  # When skill_create=true, auto_trigger is always true
                language=language,
            )
            self._skill_create_rail = rail
            logger.info("[JiuWenSwarmDeepAdapter] SkillCreateRail created with auto_trigger=True")
        except Exception as exc:
            logger.warning("[JiuWenSwarmDeepAdapter] SkillCreateRail create failed: %s", exc)
            rail = None
        return rail

    @staticmethod
    def _build_stream_event_rail() -> JiuSwarmStreamEventRail | None:
        """Build JiuSwarmStreamEventRail."""
        try:
            stream_event_rail = JiuSwarmStreamEventRail()
            logger.info("[JiuWenSwarmDeepAdapter] JiuSwarmStreamEventRail create success")
        except Exception as exc:
            logger.warning("[JiuWenSwarmDeepAdapter] JiuSwarmStreamEventRail create failed: %s", exc)
            stream_event_rail = None
        return stream_event_rail

    @staticmethod
    def _build_openclaw_history_rail() -> OpenClawHistoryRail | None:
        """Build the isolated model-runtime transcript observer."""
        if not OPENCLAW_HISTORY_ENABLED:
            return None
        try:
            rail = OpenClawHistoryRail()
            logger.info("[JiuWenSwarmDeepAdapter] OpenClawHistoryRail create success")
            return rail
        except Exception as exc:
            logger.warning(
                "[JiuWenSwarmDeepAdapter] OpenClawHistoryRail create failed: %s",
                exc,
            )
            return None

    @staticmethod
    def _build_multimodal_image_rail(
        enable_image_multimodal: bool | None = None,
    ) -> MultimodalImageRail | None:
        """Build MultimodalImageRail."""
        try:
            multimodal_image_rail = MultimodalImageRail(
                enable_image_multimodal=enable_image_multimodal,
            )
            logger.info("[JiuWenSwarmDeepAdapter] MultimodalImageRail create success")
        except Exception as exc:
            logger.warning("[JiuWenSwarmDeepAdapter] MultimodalImageRail create failed: %s", exc)
            multimodal_image_rail = None
        return multimodal_image_rail

    def _build_image_summary_rail(self, config_base: dict[str, Any]) -> Any | None:
        """Build ImageSummaryRail when image folding is on.

        摘要模型端点与主对话同通道：按主模型 api_base 分流（np:// 走命名管道，
        与 llm_np_patch 语义一致），无需 vision_config；是否生成摘要在
        after_invoke 时按「主模型 input 是否带 image」的多模态判定门控。
        The rail always registers the provider so
        ``ImageWindowOffloader`` can look up summaries.
        """
        ctx_cfg = self._config_cache.get("context_engine_config", {})
        ctx_cfg = ctx_cfg if isinstance(ctx_cfg, dict) else {}
        # 与团队路径（team_runtime_inheritance.build_member_rails）门控一致：
        # 上下文引擎整体关闭时不挂载 ImageSummaryRail，避免白跑后台摘要却无人消费。
        if not ctx_cfg.get("enabled", False):
            return None
        window_cfg = ctx_cfg.get("image_window_offloader_config", {})
        if isinstance(window_cfg, dict) and window_cfg.get("enabled") is False:
            return None
        try:
            from jiuwenswarm.agents.harness.common.rails.image_summary_rail import ImageSummaryRail

            return ImageSummaryRail()
        except Exception as exc:
            logger.warning("[JiuWenSwarmDeepAdapter] ImageSummaryRail create failed: %s", exc)
            return None

    @staticmethod
    def _build_task_planning_rail() -> TaskPlanningRail | None:
        """Build TaskPlanningRail.

        inject_prompt=True：向 system prompt 注入 todo 规划段——仅简单对话类任务
        不使用 todo，涉及工具调用/任务拆分的情景都需要调用 todo 工具。
        """
        try:
            task_planning_rail = TaskPlanningRail(
                inject_prompt=True,
                **build_product_task_planning_kwargs(),
            )
            logger.info("[JiuWenSwarmDeepAdapter] TaskPlanningRail create success")
        except Exception as exc:
            logger.warning("[JiuWenSwarmDeepAdapter] TaskPlanningRail create failed: %s", exc)
            task_planning_rail = None
        return task_planning_rail

    @staticmethod
    def _build_todo_progress_rail(mode: str = "agent") -> TodoProgressRail | None:
        """Build TodoProgressRail（主 agent 的 todo 进度度量、todo 工具串行与写入回执）。"""
        try:
            return TodoProgressRail(mode=mode)
        except Exception as exc:
            logger.error("[JiuWenSwarmDeepAdapter] TodoProgressRail create failed: %s", type(exc).__name__)
            return None

    def _build_subagent_rail(self) -> SubagentRail | None:
        """Build SubagentRail for subagent delegation."""
        try:
            subagent_rail = BrowserTaskPromptRail(
                include_usage_rules=self._include_outer_subagent_usage_rules(),
            )
            logger.info("[JiuWenSwarmDeepAdapter] SubagentRail create success")
        except Exception as exc:
            logger.warning("[JiuWenSwarmDeepAdapter] SubagentRail create failed: %s", exc)
            subagent_rail = None
        return subagent_rail

    def _build_structured_ask_user_rail(self) -> StructuredAskUserRail | None:
        """Build StructuredAskUserRail for agent mode clarification."""
        try:
            return StructuredAskUserRail(language=self._resolve_prompt_language())
        except Exception as exc:
            logger.warning("[JiuWenSwarmDeepAdapter] StructuredAskUserRail create failed: %s", exc)
            return None

    @staticmethod
    def _build_security_rail() -> SecurityRail | None:
        """Build SecurityPromptRail."""
        try:
            security_prompt_rail = SecurityRail()
            logger.info("[JiuWenSwarmDeepAdapter] SecurityPromptRail create success")
        except Exception as exc:
            logger.warning("[JiuWenSwarmDeepAdapter] SecurityPromptRail create failed: %s", exc)
            security_prompt_rail = None
        return security_prompt_rail

    # 重索引延时（秒）：embedding 配置变更后，延后这段时间再跑一次全量重索引。
    # 配合 _schedule_memory_reindex 的 debounce，连续改多次只在最后一次后跑一次。
    _MEMORY_REINDEX_DELAY_SECONDS: float = 5.0
    _MEMORY_REINDEX_KEYS: set[tuple[str, str]] = set()
    _MEMORY_REINDEX_KEYS_LOCK = threading.Lock()

    @staticmethod
    def _embedding_config_fingerprint(config: dict | None) -> str:
        """计算 config.yaml embed 段的配置指纹，用于检测是否变化。

        归一化逻辑与 openjiuwen OpenAICompatibleEmbeddingProvider.normalize_base_url
        保持一致（去尾斜杠 + 去尾 /embeddings），使等价 endpoint 不会被误判为变化。
        api_key 取 sha256 截断，不明文比较。
        """
        embed = config.get("embed") if isinstance(config, dict) else None
        if not isinstance(embed, dict):
            return ""
        api_key = str(embed.get("embed_api_key") or "")
        base_url = str(embed.get("embed_base_url") or "").strip()
        # 与 provider 侧归一化一致：去尾 /embeddings 再去尾斜杠
        if base_url.endswith("/embeddings"):
            base_url = base_url.rsplit("/embeddings", 1)[0]
        while base_url.endswith("/"):
            base_url = base_url[:-1]
        model = str(embed.get("embed_model") or "")
        api_key_hash = hashlib.sha256(api_key.encode()).hexdigest()[:16]
        return f"{model}:{base_url}:{api_key_hash}"

    def _schedule_memory_reindex(self) -> None:
        """延时后对记忆重新索引（debounce：多次触发只跑最后一次）。

        前提：调用前 MemoryRail 已按新 embedding 配置重建（_embedding_config 已刷新），
        且 openjiuwen lite 的 INDEX_CACHE 已清（aclose_memory_manager_cache）。
        这样延时到期时 init_memory_manager_async 会用新配置建新 manager + 新 provider。
        """
        workspace = os.path.normcase(os.path.abspath(self._workspace_dir or ""))
        reindex_key = (workspace, self._memory_embedding_fingerprint)
        with self._MEMORY_REINDEX_KEYS_LOCK:
            if reindex_key in self._MEMORY_REINDEX_KEYS:
                logger.info(
                    "[JiuWenSwarmDeepAdapter] memory reindex coalesced: workspace=%s",
                    workspace,
                )
                return
            self._MEMORY_REINDEX_KEYS.add(reindex_key)
        if self._memory_reindex_task is not None and not self._memory_reindex_task.done():
            self._memory_reindex_task.cancel()
        self._memory_reindex_task = asyncio.create_task(
            self._do_memory_reindex(reindex_key)
        )

    async def _do_memory_reindex(self, reindex_key: tuple[str, str]) -> None:
        try:
            await asyncio.sleep(self._MEMORY_REINDEX_DELAY_SECONDS)
            rail = self._memory_rail
            if rail is None:
                return
            manager = await self._get_current_memory_manager()
            if manager is None:
                logger.warning(
                    "[JiuWenSwarmDeepAdapter] memory reindex skipped: manager unavailable"
                )
                return
            await manager.sync(reason="embed_config_changed", force=True)
            logger.info(
                "[JiuWenSwarmDeepAdapter] memory reindexed after embedding config change"
            )
        except asyncio.CancelledError:
            pass
        except Exception as e:
            logger.warning("[JiuWenSwarmDeepAdapter] memory reindex failed: %s", e)
        finally:
            with self._MEMORY_REINDEX_KEYS_LOCK:
                self._MEMORY_REINDEX_KEYS.discard(reindex_key)

    async def _get_current_memory_manager(self):
        """获取当前 MemoryRail 对应的 memory manager（必要时按新配置重建）。

        rail 重建后其 _embedding_config 已是最新值；但 manager 在 rail 首次 invoke
        前可能尚未 init，这里主动调 init_memory_manager_async 触发初始化/复用。
        """
        from openjiuwen.core.memory.lite.memory_tools import init_memory_manager_async

        rail = self._memory_rail
        if rail is None:
            return None
        embedding_config = getattr(rail, "_embedding_config", None)
        workspace = self._get_memory_workspace()
        agent_id = getattr(getattr(self._instance, "card", None), "id", None) or "default"
        try:
            return await init_memory_manager_async(
                workspace=workspace,
                agent_id=agent_id,
                embedding_config=embedding_config,
                sys_operation=self._sys_operation,
            )
        except Exception as e:
            logger.warning("[JiuWenSwarmDeepAdapter] init memory manager failed: %s", e)
            return None

    def _get_memory_workspace(self):
        """构造记忆用的 Workspace 对象（与 _make_deep_agent_config 中构造方式一致）。"""
        resolved_language = getattr(self, "_resolved_language", None) or "zh"
        return Workspace(root_path=self._workspace_dir or "./", language=resolved_language)

    def _build_memory_rail(self, mode: str) -> MemoryRail | None:
        try:
            config = get_config()
            embed_config = config.get("embed") if isinstance(config, dict) else None
            has_api_key = (
                embed_config.get("embed_api_key") if isinstance(embed_config, dict) else None
            )
            has_base_url = (
                embed_config.get("embed_base_url") if isinstance(embed_config, dict) else None
            )
            has_model = embed_config.get("embed_model") if isinstance(embed_config, dict) else None
            if not all([has_api_key, has_base_url, has_model]):
                logger.warning(
                    "[JiuWenSwarmDeepAdapter] MemoryRail create failed: No available embedding config"
                )
            self._is_proactive_memory = is_proactive_memory(mode, config)
            memory_rail = MemoryRail(
                embedding_config=EmbeddingConfig(
                    model_name=embed_config.get("embed_model"),
                    base_url=embed_config.get("embed_base_url"),
                    api_key=embed_config.get("embed_api_key"),
                ),
                is_proactive=self._is_proactive_memory,
            )
            logger.info("[JiuWenSwarmDeepAdapter] MemoryRail create success")
        except Exception as exc:
            logger.warning("[JiuWenSwarmDeepAdapter] MemoryRail create failed: %s", exc)
            memory_rail = None
        return memory_rail

    @staticmethod
    def _build_heartbeat_rail() -> HeartbeatRail | None:
        """Build HeartbeatRail."""
        try:
            heartbeat_rail = HeartbeatRail()
            logger.info("[JiuWenSwarmDeepAdapter] HeartbeatRail create success")
        except Exception as exc:
            logger.warning("[JiuWenSwarmDeepAdapter] HeartbeatRail create failed: %s", exc)
            heartbeat_rail = None
        return heartbeat_rail

    @staticmethod
    def _build_avatar_rail() -> Any | None:
        """Build AvatarPromptRail for digital avatar mode."""
        try:
            from jiuwenswarm.agents.harness.common.rails.avatar_rail import AvatarPromptRail

            rail = AvatarPromptRail()
            logger.info("[JiuWenSwarmDeepAdapter] AvatarPromptRail create success")
            return rail
        except Exception as exc:
            logger.warning("[JiuWenSwarmDeepAdapter] AvatarPromptRail create failed: %s", exc)
            return None

    @staticmethod
    def _build_memory_forbidden_rail() -> Any | None:
        """Build the execution-time sensitive-memory write guard."""
        try:
            from jiuwenswarm.agents.harness.common.rails.memory_forbidden_rail import (
                MemoryForbiddenRail,
            )

            rail = MemoryForbiddenRail()
            logger.info("[JiuWenSwarmDeepAdapter] MemoryForbiddenRail create success")
            return rail
        except Exception as exc:
            logger.warning("[JiuWenSwarmDeepAdapter] MemoryForbiddenRail create failed: %s", exc)
            return None

    @staticmethod
    def _build_llm_retry_rail(config_base: dict[str, Any] | None = None) -> LLMRetryRail | None:
        try:
            config_base = config_base or get_config()
            guard_cfg = config_base.get("execution_guard", {}) if isinstance(config_base, dict) else {}
            retry_cfg = guard_cfg.get("llm_retry_rail", {}) if isinstance(guard_cfg, dict) else {}
            if retry_cfg.get("enabled", False) is not True:
                logger.info("[JiuWenSwarmDeepAdapter] LLMRetryRail disabled by config")
                return None
            rail = LLMRetryRail(
                max_retries=retry_cfg.get("max_retries", 2),
                repeat_min_pattern_chars=retry_cfg.get("repeat_min_pattern_chars", 2),
                repeat_max_pattern_chars=retry_cfg.get("repeat_max_pattern_chars", 64),
                repeat_min_count=retry_cfg.get("repeat_min_count", 6),
                repeat_min_total_chars=retry_cfg.get("repeat_min_total_chars", 160),
                repeat_window_chars=retry_cfg.get("repeat_window_chars", 1024),
                single_char_repeat_count=retry_cfg.get("single_char_repeat_count", 100),
            )
            logger.info("[JiuWenSwarmDeepAdapter] LLMRetryRail create success")
            return rail
        except Exception as exc:
            logger.warning("[JiuWenSwarmDeepAdapter] LLMRetryRail create failed: %s", exc)
            return None

    def _build_circuit_breaker_rail(self) -> CircuitBreakerRail | None:
        try:
            guard_cfg = (get_config() or {}).get("execution_guard") or {}
            cb_cfg = guard_cfg.get("circuit_breaker") or {}
            if cb_cfg.get("enabled", False) is not True:
                logger.info("[JiuWenSwarmDeepAdapter] CircuitBreakerRail disabled by config")
                return None
            defaults = CircuitBreakerConfig()
            config = CircuitBreakerConfig(
                warning_threshold=cb_cfg.get("warning_threshold", defaults.warning_threshold),
                critical_threshold=cb_cfg.get("critical_threshold", defaults.critical_threshold),
                global_breaker_threshold=cb_cfg.get(
                    "global_breaker_threshold", defaults.global_breaker_threshold
                ),
                unknown_tool_threshold=cb_cfg.get(
                    "unknown_tool_threshold", defaults.unknown_tool_threshold
                ),
            )
            rail = CircuitBreakerRail(config, language=self._resolve_output_language())
            logger.info("[JiuWenSwarmDeepAdapter] CircuitBreakerRail create success")
            return rail
        except Exception as exc:
            logger.warning("[JiuWenSwarmDeepAdapter] CircuitBreakerRail create failed: %s", exc)
            return None

    def _build_model_response_guard_rail(self) -> ModelResponseGuardRail | None:
        """模型响应语义守卫：流不完整（缺 finish_reason）/ 空产出 → MODEL_CALL_FAILED.

        对应 JiuwenTest 缺陷守护用例 mf_002（SSE 中途断连）/ mf_006（空响应）：
        两类异常原本会被当作正常完成（终止帧 succeeded + 0 chat.error）。
        默认启用，execution_guard.model_response_guard.enabled=false 可关闭。
        """
        try:
            guard_cfg = (get_config() or {}).get("execution_guard") or {}
            mr_cfg = guard_cfg.get("model_response_guard") or {}
            if mr_cfg.get("enabled", True) is not True:
                logger.info("[JiuWenSwarmDeepAdapter] ModelResponseGuardRail disabled by config")
                return None
            rail = ModelResponseGuardRail(
                check_incomplete_stream=mr_cfg.get("check_incomplete_stream", True),
                check_empty_response=mr_cfg.get("check_empty_response", True),
            )
            logger.info("[JiuWenSwarmDeepAdapter] ModelResponseGuardRail create success")
            return rail
        except Exception as exc:
            logger.warning("[JiuWenSwarmDeepAdapter] ModelResponseGuardRail create failed: %s", exc)
            return None

    def _build_cspl_sentinel_rail(self) -> CsplSentinelRail | None:
        from jiuwenswarm.common.behavior_security import BehaviorSecurityBridge, desktop_security_active
        if desktop_security_active():
            from jiuwenswarm.agents.harness.common.rails.behavior_security_rail import BehaviorSecurityRail
            from jiuwenswarm.common.config import get_config
            return BehaviorSecurityRail(BehaviorSecurityBridge(get_config()))
        try:
            cspl_cfg = CsplConfig.load()
            if not cspl_cfg.enabled:
                logger.info("[JiuWenSwarmDeepAdapter] CsplSentinelRail disabled by config")
                return None
            rail = CsplSentinelRail(cspl_cfg)
            logger.info("[JiuWenSwarmDeepAdapter] CsplSentinelRail create success")
            return rail
        except Exception as exc:
            logger.warning("[JiuWenSwarmDeepAdapter] CsplSentinelRail create failed: %s", exc)
            return None

    def _include_outer_subagent_usage_rules(self) -> bool:
        """Whether to include the standalone ``# Subagent Usage Rules`` section.

        All three first-party modes keep the concise runtime subsection, but
        omit this separate task-tool prompt section.
        """
        return False

    def _include_runtime_subagent_usage_rules(self) -> bool:
        """Whether Runtime Environment includes its ``## Subagent`` subsection."""
        return True

    def _build_runtime_prompt_rail(self) -> RuntimePromptRail | None:
        """Build RuntimePromptRail for per-model-call time/channel/runtime injection."""
        try:
            default_channel = (
                "acp"
                if self._is_acp_tool_profile(self._instance_overrides)
                else self._resolve_prompt_channel()
            )
            rail = RuntimePromptRail(
                language=self._resolve_runtime_language(),
                channel=default_channel,
                include_subagent_usage_rules=self._include_runtime_subagent_usage_rules(),
            )
            logger.info("[JiuWenSwarmDeepAdapter] RuntimePromptRail create success")
        except Exception as exc:
            logger.warning("[JiuWenSwarmDeepAdapter] RuntimePromptRail create failed: %s", exc)
            rail = None
        return rail

    def _build_background_notification_rail(self) -> BackgroundTaskNotificationRail:
        """Build the rail that delivers finished background-task notifications.

        Delivery happens per model call (turn boundary): finished, unconsumed
        tasks of this session are injected as <task-notification> blocks right
        before the current user input, until the model reads or kills them.
        """
        return BackgroundTaskNotificationRail(session_id=self._parent_session_id)

    def _build_identity_rail(self) -> IdentityRail | None:
        """Build IdentityRail to load IDENTITY.md into the identity section."""
        try:
            default_identity = next(
                (section for section in self._build_static_system_prompt_sections()
                 if section.name == "identity"),
                None,
            )
            rail = IdentityRail(
                language=self._resolve_runtime_language(),
                default_identity_section=default_identity,
            )
            logger.info("[JiuWenSwarmDeepAdapter] IdentityRail create success")
        except Exception as exc:
            logger.warning("[JiuWenSwarmDeepAdapter] IdentityRail create failed: %s", exc)
            rail = None
        return rail

    def _build_skill_retrieval_prompt_rail(self) -> SkillRetrievalPromptRail | None:
        """Build lightweight agentic skill retrieval prompt guidance."""
        if not is_skill_retrieval_enabled():
            return None
        try:
            return SkillRetrievalPromptRail(
                manager=self._skill_manager,
                visible_skill_names=self._visible_skill_names_for_list_skill,
            )
        except Exception as exc:
            logger.warning("[JiuWenSwarmDeepAdapter] SkillRetrievalPromptRail create failed: %s", exc)
            return None

    async def refresh_skill_rails(self) -> None:
        """轻量刷新 skill 相关 rail，避免全量重建 agent 实例.

        uninstall 后调用：SkillUseRail.reload_skills() 重新扫描 skills_dir，
        增量移除已删除 skill 的缓存；同步更新 disabled_skills。
        """
        new_disabled = set(self._skill_manager.list_execution_disabled_skills())
        if self._skill_rail is not None:
            if self._skill_rail.disabled_skills != new_disabled:
                self._skill_rail.disabled_skills = new_disabled
            try:
                await self._skill_rail.reload_skills()
            except Exception as exc:
                logger.warning("[JiuWenSwarmDeepAdapter] skill rail reload failed: %s", exc)
        if self._skill_evolution_rail is not None:
            if getattr(self._skill_evolution_rail, "disabled_skills", None) != new_disabled:
                try:
                    self._skill_evolution_rail.disabled_skills = new_disabled
                except (AttributeError, TypeError):
                    pass

    async def refresh_skill_rails_for_all_sessions(self) -> None:
        """skills.toggle 后调用（root adapter）：把最新 disabled_skills 扇出到全部存活
        session adapter，使启停在存量会话的下一轮模型调用即生效（SkillUseRail 每轮
        构建提示词时按 disabled_skills 过滤；此前 root 重建不级联，要等 reload/新会话）。
        """
        if self._is_session_scoped_adapter:
            return
        for sid, adapter in list(getattr(self, "_session_adapters", {}).items()):
            try:
                await adapter.refresh_skill_rails()
            except Exception as exc:
                logger.warning(
                    "[JiuWenSwarmDeepAdapter] skill rail fan-out failed: session_id=%s error=%s",
                    sid,
                    exc,
                )

    def _build_symphony_orchestration_rail(
        self,
    ) -> SymphonyOrchestrationRail | None:
        """Build dynamic Symphony orchestration prompt guidance."""
        try:
            return SymphonyOrchestrationRail(
                config_base=lambda: self._config_base_cache,
            )
        except Exception as exc:
            logger.warning(
                "[JiuWenSwarmDeepAdapter] SymphonyOrchestrationRail create failed: %s",
                exc,
            )
            return None

    @staticmethod
    def _build_invocation_context_rail() -> InvocationContextRail:
        """Build the always-on explicit invocation context rail."""

        return InvocationContextRail()

    def _instantiate_rails(
        self,
        rail_infos: list["_RailBuildInfo"],
        config_base: dict[str, Any],
    ) -> list[Any]:
        """Build each declared rail in order, then attach the standing ones.

        Shared by the agent and code rail sets, which differ only in what they
        declare. Rail construction is the bulk of ``create_instance``, so each
        one is timed separately and the breakdown is logged slowest-first once
        the total crosses :data:`_SLOW_RAIL_BUILD_MS` — an aggregate over a
        dozen-plus rails says nothing about which to look at.

        The always-on InvocationContextRail is assembled here (first position)
        rather than in the per-mode ``rail_infos`` declarations, so no adapter
        can ship without it.

        Args:
            rail_infos: Rails to build, in the order they should be attached.
            config_base: Full config snapshot, used for the user hook rail.

        Returns:
            The successfully built rails. A rail whose builder returns None is
            skipped with a warning rather than failing the whole set.
        """
        log_prefix = f"[{type(self).__name__}]"
        stage_timer = StageTimer()
        rails_list = []

        # InvocationContextRail 是全模式常驻 rail：负责把每轮的 InvocationContext
        # （计费 trace）绑定进 DeepAgent 常驻执行任务的 contextvar。桌面普通对话走
        # attach_output + send_input 的会话级常驻运行时，模型调用执行在会话首轮创建
        # 的 supervisor/round 任务树里（asyncio.create_task 只拷贝创建时刻的上下文），
        # 没有本 rail 的 before_invoke/before_task_iteration 逐轮改绑，次轮起模型调用的
        # x-hag-trace-id 会冻结在首轮——服务端按 trace 归集计费，后续轮 consumedPoints
        # 恒为 0（2026-09-20 实测：code 模式 _build_agent_rails 漏挂本 rail 导致）。
        # 因此装配收口在本共享函数（agent/code 两套 rail 声明都经过这里），并固定在
        # 首位：先于其他可能自发模型调用的 rail 完成绑定。
        invocation_rail = self._build_invocation_context_rail()
        stage_timer.mark("invocation_context_rail")
        self._invocation_context_rail = invocation_rail
        rails_list.append(invocation_rail)

        for info in rail_infos:
            rail_instance = info.build_func(**info.params)
            stage_timer.mark(info.attr_name.lstrip("_"))
            if rail_instance is not None:
                setattr(self, info.attr_name, rail_instance)
                rails_list.append(rail_instance)
            else:
                logger.warning("%s Rail %s build returned None", log_prefix, info.attr_name)

        # 用户配置的 hooks（UserHookRail）
        try:
            hooks_config = load_hooks_config(config_base)
            if hooks_config.events:
                rails_list.append(UserHookRail(hooks_config))
                logger.info(
                    "%s UserHookRail loaded with %d event types",
                    log_prefix,
                    len(hooks_config.events),
                )
        except Exception as exc:
            logger.warning("%s Failed to load UserHookRail: %s", log_prefix, exc)
        stage_timer.mark("user_hook_rail")

        # Observability rail: opens an agent-layer span (agent.<name>.task_iteration.<n>
        # for task-loop runs, or agent.<name>.invoke for single-round) under the root
        # run span per iteration/round. It is the only thing that creates the
        # task_iteration / invoke spans that llm.call + tool.* nest under. It
        # self-disables (before_* returns early when get_team_span() is None), so
        # attaching it unconditionally is safe and also adapts to runtime
        # enable/disable of agent_observability without rebuilding the agent.
        try:
            from openjiuwen.agent_teams.observability.rail import ObservabilityRail

            rails_list.append(ObservabilityRail())
        except Exception as exc:
            logger.warning("%s Failed to attach ObservabilityRail: %s", log_prefix, exc)
        stage_timer.mark("observability_rail")

        # MCP 工具 project_id 自动注入 rail：从 session 元数据获取 project_id，
        # 在 MCP 工具调用前自动注入到 tool_args，确保 MCP server 拿到正确的隔离键。
        # MCP stdio server 是长驻进程，环境变量无法动态切换，此 rail 解决了
        # 用户在不同 project 间切换时 project_id 跟不上的问题。
        try:
            from jiuwenswarm.server.hooks.mcp_project_id_rail import McpProjectIdRail

            rails_list.append(McpProjectIdRail(session_id=self._parent_session_id))
        except Exception as exc:
            logger.warning("%s Failed to attach McpProjectIdRail: %s", log_prefix, exc)
        stage_timer.mark("mcp_project_id_rail")

        total_ms = stage_timer.total_ms()
        log_rail_build = _stage_breakdown_logger(total_ms, _SLOW_RAIL_BUILD_MS)
        log_rail_build(
            "[AgentServer] agent rails built: adapter=%s count=%d total_ms=%.1f %s",
            type(self).__name__,
            len(rails_list),
            total_ms,
            stage_timer.render(slowest_first=True),
        )
        return rails_list

    def _build_work_agent_mode_rail(self) -> Any | None:
        """构建 work profile 的 plan rail（只读白名单 + 通用工作计划提示词）。

        与 code 侧的区别只在构造参数：work 使用通用工作提示词，
        白名单只放调研与计划文件写入，其余会产生业务副作用的工具在 plan 期间
        一律被拦截。
        """
        try:
            from jiuwenswarm.agents.harness.work.rails.work_agent_mode_rail import (
                WorkAgentModeRail,
            )

            return WorkAgentModeRail(language=self._resolve_output_language())
        except Exception as exc:
            logger.warning("[JiuWenSwarmDeepAdapter] WorkAgentModeRail create failed: %s", exc)
            return None

    @staticmethod
    def _build_xiaoyi_default_tool_visibility_rail() -> XiaoyiDefaultToolVisibilityRail:
        """Build the final model-tool filter shared by all Xiaoyi Work modes."""
        return XiaoyiDefaultToolVisibilityRail()

    def _initialize_dynamic_experts(self, config_base: dict[str, Any]) -> None:
        """Share the feature switch across cold, session-scoped and rebuilt adapters."""
        self._dynamic_experts_enabled = is_dynamic_experts_enabled(config_base)

    @staticmethod
    def _is_dynamic_expert_single_mode(mode: str, sub_mode: str | None = None) -> bool:
        """Accept registered single-agent profiles, including their plan entrypoint.

        A plan round retains its task context, but the rails only permit planning
        and execution after the normal plan-approval flow restores normal mode.
        """
        from jiuwenswarm.common.mode_matrix import base_mode_without_plan, is_team_mode
        from jiuwenswarm.common.mode_profiles import WORK_MODE_PROFILES

        if sub_mode not in {None, "normal", "plan"} or is_team_mode(mode):
            return False
        normal_mode = base_mode_without_plan(mode)
        return any(
            normal_mode in {profile.single_canonical, profile.manager_mode}
            for profile in WORK_MODE_PROFILES.values()
        )

    def _dynamic_expert_rail_infos(self, mode: str) -> list[_RailBuildInfo]:
        if not self._dynamic_experts_enabled or not self._is_dynamic_expert_single_mode(
            mode, self._session_instance_sub_mode,
        ):
            return []
        return [
            _RailBuildInfo("_dynamic_expert_rail", self._build_dynamic_expert_rail),
            _RailBuildInfo("_dynamic_expert_confirmation_rail", self._build_dynamic_expert_confirmation_rail),
        ]

    def _register_dynamic_expert_tools(self, agent_id: str) -> list[Any]:
        if not self._dynamic_experts_enabled or not self._is_dynamic_expert_single_mode(
            self._session_instance_mode, self._session_instance_sub_mode,
        ):
            return []
        from jiuwenswarm.symphony.expert_team import ExpertPlanTool

        tool = ExpertPlanTool(lambda session_id: self._dynamic_expert_rounds.get(session_id))
        self._register_agent_owned_tool(tool, agent_id)
        return [tool.card]

    def _build_dynamic_expert_rail(self) -> Any:
        from jiuwenswarm.symphony.expert_team import DynamicExpertRail

        return DynamicExpertRail(lambda session_id: self._dynamic_expert_rounds.get(session_id))

    def _build_dynamic_expert_confirmation_rail(self) -> Any:
        from jiuwenswarm.symphony.expert_confirmation import DynamicExpertConfirmationRail

        return DynamicExpertConfirmationRail(lambda session_id: self._dynamic_expert_rounds.get(session_id))

    @staticmethod
    def _build_work_plan_approval_rail() -> Any | None:
        """构建 work plan 的审批 rail（``exit_plan_mode`` 即时弹窗）。"""
        try:
            from jiuwenswarm.agents.harness.code.rails.code_plan_approval_interrupt_rail import (
                PlanApprovalInterruptRail,
            )

            return PlanApprovalInterruptRail()
        except Exception as exc:
            logger.warning(
                "[JiuWenSwarmDeepAdapter] PlanApprovalInterruptRail create failed: %s", exc
            )
            return None

    def _build_agent_rails(
        self,
        config: dict[str, Any],
        config_base: dict[str, Any],
        *,
        mode: str = "agent",
    ) -> list[Any]:
        """Build DeepAgent rails consistently for cold start and hot reload."""
        rail_infos = [
            # InvocationContextRail 不在此声明：它是全模式常驻 rail，由
            # _instantiate_rails 统一装配在首位（agent/code 共用），见该函数注释。
            _RailBuildInfo("_runtime_prompt_rail", self._build_runtime_prompt_rail),
            _RailBuildInfo(
                "_background_notification_rail",
                self._build_background_notification_rail,
            ),
            _RailBuildInfo("_identity_rail", self._build_identity_rail),
            _RailBuildInfo("_response_prompt_rail", self._build_response_prompt_rail),
            _RailBuildInfo(
                "_multimodal_image_rail",
                self._build_multimodal_image_rail,
                {
                    "enable_image_multimodal": self._resolve_enable_read_image_multimodal(config),
                },
            ),
            _RailBuildInfo(
                "_image_summary_rail",
                self._build_image_summary_rail,
                {"config_base": config_base},
            ),
            _RailBuildInfo("_stream_event_rail", self._build_stream_event_rail),
            *(
                [_RailBuildInfo("_openclaw_history_rail", self._build_openclaw_history_rail)]
                if OPENCLAW_HISTORY_ENABLED
                else []
            ),
            _RailBuildInfo("_task_planning_rail", self._build_task_planning_rail),
            _RailBuildInfo("_todo_progress_rail", self._build_todo_progress_rail, {"mode": mode}),
            _RailBuildInfo("_security_rail", self._build_security_rail),
            _RailBuildInfo("_heartbeat_rail", self._build_heartbeat_rail),
            _RailBuildInfo(
                "_llm_retry_rail",
                self._build_llm_retry_rail,
                {"config_base": config_base},
            ),
            _RailBuildInfo(
                "_model_response_guard_rail",
                self._build_model_response_guard_rail,
            ),
            _RailBuildInfo("_circuit_breaker_rail", self._build_circuit_breaker_rail),
            _RailBuildInfo("_cspl_sentinel_rail", self._build_cspl_sentinel_rail),
            _RailBuildInfo(
                "_tool_visibility_rail",
                self._build_xiaoyi_default_tool_visibility_rail,
            ),
            *self._dynamic_expert_rail_infos(mode),
            _RailBuildInfo("_avatar_rail", self._build_avatar_rail),
            _RailBuildInfo("_memory_forbidden_rail", self._build_memory_forbidden_rail),
            _RailBuildInfo("_subagent_rail", self._build_subagent_rail),
            _RailBuildInfo(
                "_permission_rail",
                build_permission_rail,
                {
                    "config": config_base,
                    "llm": self._model,
                    "model_name": config_base.get("models", {})
                    .get("default", {})
                    .get("model_client_config", {})
                    .get("model_name", "gpt-4"),
                },
            ),
        ]
        _ctx_engine_cfg = self._config_cache.get("context_engine_config", {})
        _ctx_engine_enabled = _ctx_engine_cfg.get("enabled", False) if isinstance(_ctx_engine_cfg, dict) else False
        if _ctx_engine_enabled:
            rail_infos.append(
                _RailBuildInfo(
                    "_context_processor_rail",
                    _build_context_processor_rail,
                    {"config": self._config_cache},
                )
            )
        else:
            logger.info(
                "[JiuWenSwarmDeepAdapter] ContextProcessorRail skipped at cold start "
                "(context_engine_config.enabled=false)"
            )

        # xiaoyi 渠道按端侧版本/设备类型分流（_xiaoyi_interaction_supported，
        # app_ver 达到对应门限才参与 AskUser 交互）：装配期会话 adapter 尚未收到首条请求、
        # 版本未上报，保守摘除 permission_rail；支持选项卡的会话由每请求的
        # _set_permission_rail_enabled（_update_runtime_config）按版本补挂。
        if self._is_xiaoyi_channel() and not self._xiaoyi_interaction_supported():
            rail_infos = [
                info for info in rail_infos if info.attr_name != "_permission_rail"
            ]

        # SkillEvolutionRail 不在冷启动时挂载，由 _update_rails_for_mode 按 mode 按需注册/注销
        # 智能模式下关闭自演进，plan 模式下按配置启用

        # MemoryRail 不在冷启动时挂载，由 _update_rails_for_mode 按 mode 按需注册/注销

        if self._filesystem_rail_enabled_for_profile():
            rail_infos.insert(1, _RailBuildInfo("_filesystem_rail", self._build_filesystem_rail))
        else:
            self._filesystem_rail = None
        rail_infos.insert(
            2 if self._filesystem_rail_enabled_for_profile() else 1,
            _RailBuildInfo(
                "_skill_rail",
                self._build_skill_rail,
                {"config": config, "include_tools": self._skill_include_tools_for_profile()},
            ),
        )
        rail_infos.insert(
            3 if self._filesystem_rail_enabled_for_profile() else 2,
            _RailBuildInfo("_skill_retrieval_prompt_rail", self._build_skill_retrieval_prompt_rail),
        )
        rail_infos.insert(
            4 if self._filesystem_rail_enabled_for_profile() else 3,
            _RailBuildInfo(
                "_symphony_orchestration_rail",
                self._build_symphony_orchestration_rail,
            ),
        )
        # ask_user_rail：xiaoyi 渠道装配期版本未上报，保守不挂；支持的会话由
        # _update_agent_rails/_set_user_interaction_enabled 首请求补挂。
        if (
            isinstance(mode, str)
            and mode.startswith("agent")
            and self._xiaoyi_interaction_supported()
        ):
            rail_infos.append(_RailBuildInfo("_ask_user_rail", self._build_structured_ask_user_rail))

            # work 单 agent 常挂 plan rails，与 code 侧一致：plan 是会话运行期状态，
            # 不是另一种 agent 装配，所以不能按 sub_mode 决定挂不挂——否则开关 Plan
            # 就得换 agent 实例，内存里的对话上下文会跟着一起丢。
            #
            # 非 plan 态它们几乎不做事：``AgentModeRail.before_model_call`` 会把
            # enter/exit_plan_mode 从模型可见工具里滤掉（``WorkAgentModeRail`` 再补上
            # switch_mode），审批 rail 只拦 ``exit_plan_mode``，普通模式下不会触发。
            rail_infos.append(
                _RailBuildInfo("_work_agent_mode_rail", self._build_work_agent_mode_rail)
            )
            rail_infos.append(
                _RailBuildInfo("_work_plan_approval_rail", self._build_work_plan_approval_rail)
            )

        return self._instantiate_rails(rail_infos, config_base)

    @staticmethod
    def _resolve_enable_task_loop(
        config: dict[str, Any], config_base: dict[str, Any] | None
    ) -> bool:
        """Resolve enable_task_loop considering evolution rail requirements.

        SkillCreateRail and review-trigger SkillEvolutionRail follow-ups require
        task-loop mode (enable_task_loop=True) because they use
        AFTER_TASK_ITERATION events and enqueue_follow_up().
        When skill_create=True or review_trigger=True, we force enable_task_loop=True
        regardless of user config.

        Args:
            config: The react config section.
            config_base: The full config base (contains evolution.skill_create).

        Returns:
            True if task-loop should be enabled, False otherwise.
        """
        config_base = config_base or get_config()
        skill_create_enabled = get_skill_create_enabled(config_base)
        evolution_review_trigger_enabled = get_evolution_review_trigger_enabled(
            config_base,
            fallback=get_evolution_auto_scan_enabled(config_base),
        )
        configured_value = config.get("enable_task_loop", True)

        if skill_create_enabled:
            if not configured_value:
                logger.warning(
                    "[JiuWenSwarmDeepAdapter] skill_create=True requires enable_task_loop=True; "
                    "overriding user config (enable_task_loop=%s -> True)",
                    configured_value,
                )
            return True
        if evolution_review_trigger_enabled:
            if not configured_value:
                logger.warning(
                    "[JiuWenSwarmDeepAdapter] evolution.review_trigger=True requires "
                    "enable_task_loop=True; overriding user config (enable_task_loop=%s -> True)",
                    configured_value,
                )
            return True
        return configured_value

    def _make_deep_agent_config(
        self,
        *,
        model: Model,
        config: dict[str, Any],
        config_base: dict[str, Any] | None = None,
        agent_card: AgentCard,
        tool_cards: list[Any],
        rails: list[Any] | None = None,
    ) -> DeepAgentConfig:
        """与 create_deep_agent() 中 DeepAgentConfig 构造保持一致."""
        resolved_language = self._resolve_runtime_language()
        config_base = config_base or get_config()
        # 沙箱（jiuwenbox）以受限 token 写文件：workspace 根对沙箱账号没有
        # 「创建子目录」权限，运行期新建 workspace/todo 会被拒（WinError 5）。
        # 主进程预创建后，目录创建时即继承写 ACE，沙箱即可在其中写
        # <workspace>/todo/<session>/todo.json。必须在沙箱创建（会话首次
        # 沙箱操作）之前完成——agent 配置构建先于会话执行，时机满足。
        try:
            (Path(self._workspace_dir or "") / "todo").mkdir(parents=True, exist_ok=True)
        except OSError as exc:  # noqa: BLE001
            logger.warning(
                "[JiuWenSwarmDeepAdapter] ensure workspace/todo dir failed: %s", exc
            )
        workspace_obj = Workspace(root_path=self._workspace_dir or "./", language=resolved_language)
        configure_workspace_memory(workspace_obj, config_base)
        normalized_tool_cards = [
            tool.card if hasattr(tool, "card") else tool for tool in (tool_cards or [])
        ]
        configured_subagents, should_add_general_agent = self._build_configured_subagents(model, config, config_base)
        return DeepAgentConfig(
            model=model,
            card=agent_card,
            tool_owner_id=self._tool_owner_id(),
            system_prompt=build_agent_identity_prompt(
                language=self._resolve_prompt_language(),
            ),
            context_engine_config=_deep_agent_context_engine_config(config),
            kv_cache_affinity_config=_deep_agent_kv_cache_affinity_config(config, model),
            enable_task_loop=self._resolve_enable_task_loop(config, config_base),
            max_iterations=config.get("max_iterations", 15),
            subagents=configured_subagents,
            add_general_purpose_agent=should_add_general_agent,
            tools=normalized_tool_cards,
            workspace=workspace_obj,
            skills=None,
            backend=None,
            sys_operation=self._sys_operation,
            language=resolved_language,
            prompt_mode=None,
            rails=rails,
            vision_model_config=self._vision_model_config,
            audio_model_config=self._audio_model_config,
            enable_read_image_multimodal=self._resolve_enable_read_image_multimodal(config),
            completion_timeout=_resolve_completion_timeout(config),
            # 渐进式工具曝光：对齐 develop 部署默认（todo 工具 always-visible 优先级最高，
            # 核心工作工具 default-visible，其余工具经 search_tools/load_tools 延迟发现）
            progressive_tool_enabled=get_progressive_tool_enabled(config_base),
            progressive_tool_always_visible_tools=get_progressive_tool_always_visible_tools(config_base),
            progressive_tool_default_visible_tools=get_progressive_tool_default_visible_tools(config_base),
        )

    def _update_permission_rail(self, config_base: dict[str, Any] | None) -> None:
        """原地更新已有 PermissionRail 配置，或在首次启用时新建。"""
        from jiuwenswarm.common.behavior_security import desktop_security_active, runtime_permission_config

        config_base = config_base or {}
        behavior_rail = getattr(self, "_cspl_sentinel_rail", None)
        bridge = getattr(behavior_rail, "bridge", None)
        if bridge is not None and hasattr(bridge, "update_config"):
            bridge.update_config(config_base)
        permission_config = runtime_permission_config(config_base)
        if self._permission_rail is not None:
            from jiuwenswarm.common.soft_delete_config import live_soft_delete_enabled

            self._permission_rail.update_config(
                permission_config,
                soft_delete_enabled=live_soft_delete_enabled,
            )
            logger.info("[JiuWenSwarmDeepAdapter] _permission_rail config hot-updated")
        elif permission_config.get("enabled", False) or desktop_security_active():
            self._permission_rail = build_permission_rail(
                config=config_base,
                llm=self._model,
                model_name=config_base.get("models", {})
                .get("default", {})
                .get("model_client_config", {})
                .get("model_name", "gpt-4"),
            )
            if self._permission_rail is not None:
                logger.info("[JiuWenSwarmDeepAdapter] _permission_rail newly created on hot-reload")

    async def _update_request_permission_rail(self, channel_id: str) -> None:
        from jiuwenswarm.common.permission_profile import current_permission_profile

        if self._permission_rail is not None or (
            channel_id not in {"xiaoyi", "a2a"} and current_permission_profile() is None
        ):
            return
        self._update_permission_rail(get_config())
        if self._permission_rail is not None:
            await self._instance.register_rail(self._permission_rail)

    def _get_current_agent_rails(
        self, config: dict[str, Any], config_base: dict[str, Any] | None = None
    ) -> list[Any]:
        """Return rail instances that need to be re-initialized on hot reload.

        SkillUseRail, ContextEngineeringRail, and MemoryRail are rebuilt on config reload.
        All other rails read language dynamically from system_prompt_builder.language
        and are updated in-place where needed — they are NOT passed to configure()
        so their existing registered state is preserved without an uninit/init cycle.
        """
        # Apply in-place updates to skill_evolution_rail (no re-init needed).
        if self._skill_evolution_rail is not None:
            self._skill_evolution_rail.update_llm(self._model, self._default_model_name)
            evolution_auto_scan = get_evolution_auto_scan_enabled(config)
            _set_skill_evolution_triggers(
                self._skill_evolution_rail,
                signal_trigger=get_evolution_signal_trigger_enabled(config),
                review_trigger=get_evolution_review_trigger_enabled(
                    config,
                    fallback=evolution_auto_scan,
                ),
            )

        # Reuse existing SkillUseRail to preserve dynamically loaded skills
        # from activate_package() / load_harness_config().  When agentic
        # retrieval is enabled, _resolve_skill_mode() forces AUTO_LIST; the
        # SkillRetrievalPromptRail then hides list_skill and the native skills
        # prompt while keeping skill_tool/read_file available.
        if self._skill_rail is None:
            self._skill_rail = self._build_skill_rail(
                config,
                include_tools=self._skill_include_tools_for_profile(),
            )
        else:
            # Update existing rail's skill_mode if changed.
            new_skill_mode = self._resolve_skill_mode(config)
            if self._skill_rail.skill_mode != new_skill_mode:
                self._skill_rail.skill_mode = new_skill_mode
            # Update disabled_skills.
            new_disabled = set(self._skill_manager.list_execution_disabled_skills())
            if self._skill_rail.disabled_skills != new_disabled:
                self._skill_rail.disabled_skills = new_disabled

        if not self._filesystem_rail_enabled_for_profile():
            self._filesystem_rail = None

        self._update_permission_rail(config_base)

        rails_list = []
        if self._skill_rail is not None:
            rails_list.append(self._skill_rail)
        if self._context_assemble_rail is not None:
            rails_list.append(self._context_assemble_rail)
        if self._context_processor_rail is not None:
            rails_list.append(self._context_processor_rail)
        if self._memory_rail is not None:
            rails_list.append(self._memory_rail)
        if self._avatar_rail is not None:
            rails_list.append(self._avatar_rail)
        if self._memory_forbidden_rail is not None:
            rails_list.append(self._memory_forbidden_rail)
        if self._permission_rail is not None:
            rails_list.append(self._permission_rail)
        return rails_list

    def _tool_owner_id(self) -> str:
        """Return the owner id qualifying this adapter's tool registrations.

        ``AgentCard.id`` is a persistence identity shared by every adapter, so
        using it as the tool owner made concurrent sessions register under the
        same ids and silently overwrite each other's instances. Scoping
        ownership by session keeps them apart and lets
        ``AbilityManager.teardown_tools`` reclaim exactly this adapter's share
        on cleanup, while checkpointer keys keep using the stable card id.

        Session ids come from clients, so the two kinds of owner live in
        separate namespaces rather than sharing one flat suffix: without the
        ``s`` marker a session literally named "root" would produce the root
        adapter's owner id and the two would overwrite each other's tools, which
        is the very collision this id exists to prevent.

        Returns:
            Owner id for this adapter: ``"<card id>_s_<session>"`` for a
            session-scoped adapter, ``"<card id>_root"`` for the root adapter.
        """
        if self._is_session_scoped_adapter:
            return f"{_AGENT_CARD_ID}_s_{self._session_adapter_key(self._parent_session_id)}"
        return f"{_AGENT_CARD_ID}_root"

    @staticmethod
    def _register_shared_tool(tool: Any) -> None:
        """Declare a tool instance shared across adapters, then register it.

        Shared here means one instance serves every adapter in the process: the
        bare id is kept and a repeated registration is an idempotent no-op, so
        the first registrant wins instead of adapters racing to replace each
        other. Two kinds of tool take this path — module-level ``@tool``
        singletons, and toolkits whose backing manager is deliberately
        process-wide (skills, symphony), where per-session instances would split
        state that is meant to be shared.

        Args:
            tool: Tool instance to share process-wide.
        """
        mark_stateless([tool])
        register_tool(tool, None)

    @staticmethod
    def _register_agent_owned_tool(tool: Any, owner_id: str) -> None:
        """Register a tool instance owned exclusively by this adapter's agent.

        ``_get_tool_cards`` runs before ``create_deep_agent``, so there is no
        AbilityManager to route through yet; :func:`register_tool` applies the
        contract it would have applied, which keeps two things true: rebuilding
        an agent rebinds the id to the fresh instance instead of failing as a
        duplicate, and the registration stays reclaimable by
        ``AbilityManager.teardown_tools`` on cleanup.

        A card that already declares itself shared wins over the call site: the
        two must agree or teardown would look for an id that was never
        registered, so the declaration on the card is the one that counts.

        Args:
            tool: Per-agent tool instance to register.
            owner_id: Owner id that this adapter's agent registers under.
        """
        if getattr(tool.card, "stateless", False):
            logger.debug(
                "[JiuWenSwarmDeepAdapter] tool %s is declared shared; registering it as shared"
                " despite the agent-owned call site",
                tool.card.name,
            )
        register_tool(tool, owner_id)

    async def _get_tool_cards(self, agent_id: str):
        """Get tool cards."""
        tool_cards = []

        # 付费搜索工具：有任意一个付费 key 就注册
        if is_paid_search_enabled():
            self._paid_search_tool = WebPaidSearchTool(
                language=self._resolve_prompt_language(), agent_id=agent_id
            )
            self._register_agent_owned_tool(self._paid_search_tool, agent_id)
            tool_cards.append(self._paid_search_tool.card)
            self._paid_search_registered = True

        for tool_cls in [WebFreeSearchTool, WebFetchWebpageTool]:
            tool_instance = tool_cls(
                language=self._resolve_prompt_language(), agent_id=agent_id
            )
            _apply_xiaoyi_fetch_webpage_description(
                tool_instance,
                self._resolve_prompt_language(),
            )
            self._register_agent_owned_tool(tool_instance, agent_id)
            tool_cards.append(tool_instance.card)

        if self._filesystem_rail_enabled_for_profile():
            self._register_shared_tool(bash_output)
            tool_cards.append(bash_output.card)
            self._register_shared_tool(bash_kill)
            tool_cards.append(bash_kill.card)
            self._register_shared_tool(bash_list)
            tool_cards.append(bash_list.card)
        
        self._vision_tools = []
        self._vision_tools_registered = False
        if self._vision_model_config is not None:
            try:
                for tool in create_vision_tools(
                    language=self._resolve_prompt_language(),
                    vision_model_config=self._vision_model_config,
                    agent_id=agent_id,
                ):
                    self._register_agent_owned_tool(tool, agent_id)
                    tool_cards.append(tool.card)
                    self._vision_tools.append(tool)
                self._vision_tools_registered = bool(self._vision_tools)
            except Exception as exc:
                self._vision_tools = []
                logger.warning(
                    "[JiuWenSwarmDeepAdapter] vision tools registration failed: %s",
                    exc,
                )

        # Do not register audio_metadata or any other audio tool by default.
        # An explicit product integration may still instantiate audio tools.
        self._audio_tools = []
        self._audio_tools_registered = False

        self._video_tool_registered = False
        if self._video_model_config and not _runtime_tool_is_disabled("video_understanding"):
            try:
                self._register_shared_tool(video_understanding)
                tool_cards.append(video_understanding.card)
                self._video_tool_registered = True
            except Exception as exc:
                logger.warning(
                    "[JiuWenSwarmDeepAdapter] video tool registration failed: %s",
                    exc,
                )

        # generate_image tool: use dedicated image_gen model config
        self._image_gen_tool_registered = False
        if self._image_gen_model_config:
            try:
                generate_image = _load_generate_image()
                self._register_shared_tool(generate_image)
                tool_cards.append(generate_image.card)
                self._image_gen_tool_registered = True
            except Exception as exc:
                logger.warning(
                    "[JiuWenSwarmDeepAdapter] generate_image tool registration failed: %s",
                    exc,
                )

        # 小艺手机端工具：由 channels.xiaoyi.phone_tools_enabled 控制
        config_base = get_config()
        xiaoyi_phone_tools_enabled = (
            config_base.get("channels", {}).get("xiaoyi", {}).get("phone_tools_enabled", False)
        )
        if xiaoyi_phone_tools_enabled and not self._xiaoyi_phone_tools_registered:
            _xiaoyi_tools = [
                get_user_location,
                create_note,
                search_notes,
                modify_note,
                create_calendar_event,
                search_calendar_event,
                search_contact,
                search_photo_gallery,
                upload_photo,
                search_file,
                upload_file,
                call_phone,
                send_sms,
                search_message,
                create_alarm,
                search_alarms,
                modify_alarm,
                delete_alarm,
                query_collection,
                add_collection,
                delete_collection,
                save_media_to_gallery,
                save_file_to_file_manager,
                convert_timestamp_to_utc8_time,
                view_push_result,
                image_reading,
                xiaoyi_gui_agent,
                huawei_id_tool,
            ]
            try:
                for xt in _xiaoyi_tools:
                    if xt.card.name in {"save_media_to_gallery", "save_file_to_file_manager"}:
                        from jiuwenswarm.agents.harness.common.tools.xiaoyi_phone_tools.save_tools import bind_save_tool

                        xt = bind_save_tool(xt, lambda: self._sys_operation)
                        self._register_agent_owned_tool(xt, agent_id)
                    else:
                        self._register_shared_tool(xt)
                    tool_cards.append(xt.card)
                self._xiaoyi_phone_tools_registered = True
                logger.info(
                    "[JiuWenSwarmDeepAdapter] %d xiaoyi phone tools registered", len(_xiaoyi_tools)
                )
            except Exception as exc:
                logger.warning(
                    "[JiuWenSwarmDeepAdapter] xiaoyi phone tools registration failed: %s", exc
                )

        # 对话内仅开放本地暂存目录和内置目录安装；网络市场仍走既有 RPC 入口。
        try:
            from openjiuwen.core.foundation.tool import LocalFunction

            skill_toolkit = SkillToolkit(manager=self._skill_manager)
            install_skill_card = ToolCard(
                id="install_skill",
                name="install_skill",
                description=(
                    "Install a skill from a local staged directory or the builtin catalog. "
                    "The complete material passes security review before activation."
                ),
                input_params={
                    "type": "object",
                    "properties": {
                        "identifier": {
                            "type": "string",
                            "description": "Absolute staged directory for source='local', or builtin skill name.",
                        },
                        "source": {"type": "string", "enum": ["local", "builtin"]},
                        "timeout_sec": {"type": "integer", "default": 60},
                    },
                    "required": ["identifier", "source"],
                },
            )
            self._register_shared_tool(LocalFunction(card=install_skill_card, func=skill_toolkit.install_skill))
            tool_cards.append(install_skill_card)
        except Exception as exc:
            logger.warning("[JiuWenSwarmDeepAdapter] local skill install registration failed: %s", exc)

        # 模型只可补写安全提示的第二行；审核原文和裁决仍由宿主直接管理。
        try:
            from jiuwenswarm.agents.harness.common.tools.security_notice_tool import get_security_notice_tool

            security_notice_tool = get_security_notice_tool()
            self._register_shared_tool(security_notice_tool)
            tool_cards.append(security_notice_tool.card)
        except Exception as exc:
            logger.warning("[JiuWenSwarmDeepAdapter] security_notice registration failed: %s", exc)

        if is_skill_retrieval_enabled():
            try:
                self._skill_retrieval_tools = self._create_skill_retrieval_tools()
                skill_retrieval_tool_names: list[str] = []
                for tool in self._skill_retrieval_tools:
                    self._register_shared_tool(tool)
                    tool_cards.append(tool.card)
                    skill_retrieval_tool_names.append(tool.card.name)
                self._skill_retrieval_tools_registered = bool(self._skill_retrieval_tools)
                logger.info(
                    "[JiuWenSwarmDeepAdapter] SkillRetrievalToolkit registered: tools=%s",
                    skill_retrieval_tool_names,
                )
            except Exception as exc:
                self._skill_retrieval_tools = []
                self._skill_retrieval_tools_registered = False
                logger.warning("[JiuWenSwarmDeepAdapter] skill retrieval tools registration failed: %s", exc)
        else:
            self._skill_retrieval_tools = []
            self._skill_retrieval_tools_registered = False
            logger.info("[JiuWenSwarmDeepAdapter] SkillRetrievalToolkit skipped: disabled")

        try:
            symphony_toolkit = SymphonyToolkit()
            symphony_tool_names: list[str] = []
            symphony_tools = symphony_toolkit.get_tools(config_base)
            for tool in symphony_tools:
                self._register_shared_tool(tool)
                tool_cards.append(tool.card)
                symphony_tool_names.append(tool.card.name)
            self._symphony_tools = list(symphony_tools)
            self._symphony_tools_registered = bool(symphony_tools)
            logger.info(
                "[JiuWenSwarmDeepAdapter] SymphonyToolkit registered: tools=%s",
                symphony_tool_names,
            )
        except Exception as exc:
            self._symphony_tools = []
            self._symphony_tools_registered = False
            logger.warning(
                "[JiuWenSwarmDeepAdapter] orchestration tools registration failed: %s",
                exc,
            )

        tool_cards.extend(self._register_dynamic_expert_tools(agent_id))

        # acp_chat: forward prompts to external stdio ACP agents (see acp_agents in config.yaml)
        try:
            acp_cfg = get_config().get("acp_agents")
            if (
                isinstance(acp_cfg, dict)
                and acp_cfg
                and not _runtime_tool_is_disabled("acp_chat")
            ):
                self._register_shared_tool(acp_chat)
                tool_cards.append(acp_chat.card)
                logger.info("[JiuWenSwarmDeepAdapter] acp_chat tool registered")
        except Exception as exc:
            logger.warning("[JiuWenSwarmDeepAdapter] acp_chat registration failed: %s", exc)

        # Unified invoke meta-tool (plugin / agent_as_a_tool). Enabled by default.
        invoke_cfg = (config_base.get("agents") or {}).get("invoke_tool") or {}
        if bool(invoke_cfg.get("enabled", True)) and not self._invoke_tool_registered:
            try:
                invoke_tool = InvokeTool()
                owner_id = self._tool_owner_id()
                self._register_agent_owned_tool(invoke_tool, owner_id)
                tool_cards.append(invoke_tool.card)
                self._invoke_tool_registered = True
                logger.info("[JiuWenSwarmDeepAdapter] invoke meta-tool registered")
            except Exception as exc:
                logger.warning(
                    "[JiuWenSwarmDeepAdapter] invoke meta-tool registration failed: %s",
                    exc,
                )

        return tool_cards

    def _bind_invoke_workspace_context(self) -> None:
        """Publish request workspace and bind real execution entries to the guard."""
        instance = getattr(self, "_instance", None)
        if (
            getattr(self, "_is_session_scoped_adapter", False)
            and instance is not None
            and callable(getattr(instance, "invoke", None))
            and callable(getattr(instance, "stream", None))
        ):
            from jiuwenswarm.server.runtime.runtime_guard_manager import assemble_guarded_agent

            assemble_guarded_agent(
                instance,
                session_id=self._parent_session_id,
                permission_rail=lambda: self._permission_rail,
                workspace=lambda: self._project_dir or self._workspace_dir or ".",
            )
        workspace = (
            getattr(self, "_project_dir", None)
            or getattr(self, "_workspace_dir", None)
            or ""
        )
        workspace_str = str(workspace).strip() if workspace else ""
        try:
            set_effective_request_workspace_dir(workspace_str or None)
        except Exception as exc:  # noqa: BLE001
            logger.debug(
                "[JiuWenSwarmDeepAdapter] set_effective_request_workspace_dir failed: %s",
                exc,
            )

    def _build_cron_tools(self) -> list[Any]:
        """Build cron tools from the shared runtime bridge."""
        return self._cron_runtime.build_tools(
            context=self._runtime_cron_tool_context,
            agent_id=self._tool_owner_id(),
            language=self._resolve_runtime_language(),
        )

    async def _proc_context_compaction(self) -> None:
        """Backward-compatible no-op hook for tests and legacy call sites."""
        return None

    def _skip_own_instance_build(self) -> bool:
        """Return whether ``create_instance`` should stop before building a DeepAgent.

        On the chat path the root (non session-scoped) adapter is only a router
        and a template holder: every turn runs on a per-session child adapter
        that owns the live DeepAgent. Building one for the root as well doubles
        tool registration, rail setup, ``ensure_initialized`` and MCP server
        registration on the critical path. The root instance is therefore built
        lazily by :meth:`ensure_instance`, which the non-chat RPCs that need a
        DeepAgent handle call first.

        Returns:
            True when the caller should return after the cheap config-cache
            section, leaving ``self._instance`` unset.
        """
        return not self._is_session_scoped_adapter and not self._root_instance_requested

    def get_live_session_instance(self, session_id: str | None) -> Any | None:
        """Return the already-running DeepAgent that owns ``session_id``.

        Chat turns run on a session-scoped child adapter, and
        ``DeepAgent.load_state`` caches its snapshot on the bound Session object.
        Callers that mutate session state outside a chat turn (plan mode sync)
        must therefore reach that instance instead of a throwaway session, or
        the running conversation keeps reading the pre-change snapshot.

        Returns:
            The live DeepAgent, or None when this session has not started one yet
            (first turn of a session) — the caller should then fall back to the
            checkpointer, which ``start_interaction`` reads on creation.
        """
        if self._is_session_scoped_adapter:
            return self._instance
        adapter = self._get_cached_session_adapter(session_id)
        if adapter is None:
            return None
        # 子适配器一定是 session 级的（``_new_session_scoped_adapter`` 建完就
        # ``mark_as_session_scoped``），所以这一跳递归只会走上面那个分支返回它自己的
        # 实例，不会再往下递归。
        return adapter.get_live_session_instance(session_id)

    def get_dynamic_expert_notice_state(self, session_id: str) -> Any | None:
        """Return the current round's text state without creating a runtime."""
        if not self._is_session_scoped_adapter:
            adapter = self._get_cached_session_adapter(session_id)
            return adapter.get_dynamic_expert_notice_state(session_id) if adapter is not None else None
        round_state = self._dynamic_expert_rounds.get(session_id)
        return round_state.notice_state if round_state is not None else None

    async def ensure_instance(self) -> Any:
        """Return this adapter's own DeepAgent, building it on first use.

        Session-scoped adapters always have one already; the root adapter builds
        it here so callers that need a DeepAgent handle outside the chat path
        (harness packages, rail toggles, session fork, code plan state, ...) keep
        working without putting that cost on every chat turn.

        Returns:
            The DeepAgent instance, or None when it could not be built.
        """
        if self._instance is not None:
            return self._instance
        if self._root_instance_lock is None:
            self._root_instance_lock = asyncio.Lock()
        async with self._root_instance_lock:
            if self._instance is not None:
                return self._instance
            self._root_instance_requested = True
            logger.info(
                "[JiuWenSwarmDeepAdapter] building root DeepAgent on demand: mode=%s sub_mode=%s",
                self._session_instance_mode,
                self._session_instance_sub_mode,
            )
            await self.create_instance(
                self._session_instance_config,
                mode=self._session_instance_mode or "agent",
                sub_mode=self._session_instance_sub_mode,
            )
            return self._instance

    async def create_instance(
        self, config: dict[str, Any] | None = None, *, mode: str = "agent", sub_mode: str = None
    ) -> None:
        """初始化 DeepAgent 实例.

        Args:
            config: 可选配置，支持以下字段：
                - agent_name: Agent 名称，默认 "main_agent"。
                - workspace_dir: 工作区目录，默认 "workspace/agent"。
                - 其余字段透传给 DeepAgentConfig。
            mode: 实例化模式，默认 "agent"，使用 create_deep_agent。
            sub_mode: 子模式
        """
        self._session_instance_config = dict(config or {}) if isinstance(config, dict) else None
        self._session_instance_mode = mode
        self._session_instance_sub_mode = sub_mode

        await self.set_checkpoint()
        await asyncio.sleep(0)

        self._dreaming_mode = mode if mode and mode.startswith("agent") else "agent"
        self._instance_overrides = dict(config or {}) if isinstance(config, dict) else {}
        load_dotenv_runtime(dotenv_path=get_env_file(), override=True)
        config_base = get_config()
        self._config_base_cache = config_base.copy()
        self._initialize_dynamic_experts(config_base)
        self._refresh_multimodal_configs(config_base)
        config = config_base.get("react", {}).copy()
        self._config_cache = config.copy()
        self._agent_name = self._instance_overrides.get(
            "agent_name", config.get("agent_name", "main_agent")
        )
        self._project_dir = self._instance_overrides.get(
            "project_dir", config.get("project_dir")
        )
        self._workspace_dir = config.get("workspace_dir", str(get_agent_workspace_dir()))
        if self._skip_own_instance_build():
            return

        model = self._create_model(config_base)
        if self._is_session_scoped_adapter:
            await self._try_init_a2x_client(config_base)
        agent_card = AgentCard(name=self._agent_name, id=_AGENT_CARD_ID)

        tool_cards = await self._get_tool_cards(self._tool_owner_id())
        self._tool_cards = tool_cards
        await asyncio.sleep(0)

        # 权限护栏由 openjiuwen PermissionInterruptRail + ToolPermissionHost 接管；
        # 无需初始化 jiuwenswarm 内置 PermissionEngine（已弃用）。

        rails_list = self._build_agent_rails(config, config_base, mode=mode)

        sys_operation = self._create_sys_operation()
        if sys_operation is None:
            raise RuntimeError("sys_operation is not available, maybe task is not running")

        self._sys_operation = sys_operation
        configured_subagents, should_add_general_agent = self._build_configured_subagents(model, config, config_base)
        should_enable_general_agent = should_add_general_agent and (
            sub_mode == "plan" or (isinstance(mode, str) and mode.startswith("agent"))
        )
        common_kwargs = dict(
            model=model,
            card=agent_card,
            tool_owner_id=self._tool_owner_id(),
            system_prompt=build_agent_identity_prompt(
                language=self._resolve_prompt_language(),
            ),
            tools=tool_cards if tool_cards else [],
            subagents=configured_subagents,
            rails=rails_list if rails_list else [],
            enable_task_loop=self._resolve_enable_task_loop(config, config_base),
            add_general_purpose_agent=should_enable_general_agent,
            max_iterations=config.get("max_iterations", 15),
            workspace=configure_workspace_memory(
                Workspace(root_path=self._workspace_dir or "./", language=self._resolve_runtime_language()),
                config_base,
            ),
            sys_operation=sys_operation,
            language=self._resolve_runtime_language(),
            auto_create_workspace=False
        )

        self._instance = create_deep_agent(
            **common_kwargs,
            context_engine_config=_deep_agent_context_engine_config(config),
            kv_cache_affinity_config=_deep_agent_kv_cache_affinity_config(config, model),
            vision_model_config=self._vision_model_config,
            audio_model_config=self._audio_model_config,
            enable_read_image_multimodal=self._resolve_enable_read_image_multimodal(config),
            enable_llm_retry_rail=((config_base.get("execution_guard") or {}).get("llm_retry_rail") or {}).get(
                "enabled", False
            ),
            completion_timeout=_resolve_completion_timeout(config),
        )

        # 装配生命周期点位：实例重建前的扩展状态重置
        # （专家旧 LoadRecord 在新实例账本里是未知 id，由 expert 扩展丢弃）
        await run_assembly_hooks(AssemblyPoint.BEFORE_INSTANCE_READY, self)

        await asyncio.sleep(0)
        await self._instance.ensure_initialized()
        self._install_structured_static_prompt_sections()
        self._bind_invoke_workspace_context()
        initial_runtime_workspace = self._project_dir or str(
            get_default_project_session_workspace_dir()
        )
        # .gitignore housekeeping 挪后台：历史上这里同步 await 的 git 子进程
        # 曾在 Windows 上悬挂，把 create_instance（乃至 warm pool 全局
        # _initialization_lock）整体卡死；纯 housekeeping 不该阻塞会话创建。
        self._schedule_project_gitignore_agent_history(initial_runtime_workspace)
        self._seed_runtime_cwd(initial_runtime_workspace, workspace=initial_runtime_workspace)
        setattr(self._instance, "_jiuwenswarm_project_dir", initial_runtime_workspace)

        self._sync_a2x_runtime_state()
        # Cron tools belong to the agent's standing toolset, not to any one
        # request; build them here so the first turn does not pay for it either.
        self._ensure_cron_tools_registered(self._parent_session_id)
        self._registered_mcp_server_ids.clear()
        self._registered_mcp_servers.clear()
        await self._register_mcp_servers_from_config(config_base, tag=f"agent.{mode}")
        logger.info(
            "[JiuWenSwarmDeepAdapter] 初始化完成: agent_name=%s, mode=%s, sub_mode=%s", self._agent_name, mode, sub_mode
        )

        # 装配生命周期点位：create 尾部扩展——packages 恢复 → 专家按
        # metadata 重放（仅 session 级子适配器，root 不装专家）→ user rails。
        # 扩展实现与执行序见 assembly_hooks.register_builtin_assembly_extensions。
        await asyncio.sleep(0)
        await run_assembly_hooks(AssemblyPoint.AFTER_INSTANCE_READY, self)

    def _schedule_project_gitignore_agent_history(self, project_dir: str | None) -> None:
        """后台执行 .gitignore housekeeping，绝不阻塞实例创建.

        历史教训：该步骤曾在 create_instance 关键路径上 await 一个
        ``git rev-parse`` 子进程；Windows 上 subprocess.run 超时 kill 后
        会无超时 communicate 等管道 EOF，管道写端一旦被其他存活进程继承
        便永久悬挂（stall-watchdog 多次抓到同一点位）。即使现已改为纯
        文件系统实现，该逻辑仍是纯 housekeeping，不值得阻塞会话创建。
        """
        if not project_dir:
            return

        async def _run() -> None:
            try:
                await asyncio.to_thread(
                    self._ensure_project_gitignore_agent_history, project_dir
                )
            except Exception as exc:  # housekeeping 失败绝不外抛
                logger.warning(
                    "[JiuWenSwarmDeepAdapter] background gitignore housekeeping failed: %s",
                    exc,
                )

        task = asyncio.create_task(
            _run(),
            name=f"gitignore-agent-history-{str(project_dir)[-24:]}",
        )
        tasks = getattr(self, "_housekeeping_tasks", None)
        if tasks is None:
            tasks = self._housekeeping_tasks = set()
        tasks.add(task)
        task.add_done_callback(tasks.discard)

    @staticmethod
    def _find_git_worktree_root(project_dir: str) -> str | None:
        """逐级向上找 .git，返回工作区根；找不到返回 None.

        普通仓库 .git 是目录，worktree/submodule 里是文件，统一用 exists
        判定。等价于 ``git rev-parse --show-toplevel`` 的桌面场景子集，
        但不 spawn 任何子进程（根除管道悬挂类卡死）。
        """
        try:
            start = Path(project_dir)
        except (OSError, ValueError):
            return None
        for candidate in (start, *start.parents):
            try:
                if (candidate / ".git").exists():
                    return str(candidate)
            except OSError:
                return None
        return None

    @staticmethod
    def _ensure_project_gitignore_agent_history(project_dir: str | None) -> None:
        """Ensure JiuwenSwarm's file operation logs stay out of project git diffs."""
        if not project_dir:
            return
        repo_root_text = JiuWenSwarmDeepAdapter._find_git_worktree_root(project_dir)
        if not repo_root_text:
            return
        gitignore_path = Path(repo_root_text) / ".gitignore"
        try:
            existing_bytes = gitignore_path.read_bytes() if gitignore_path.exists() else b""
        except OSError as exc:
            logger.warning(
                "[JiuWenSwarmDeepAdapter] read .gitignore for agent history rule failed: %s",
                exc,
            )
            return

        if JiuWenSwarmDeepAdapter._gitignore_covers_agent_history(existing_bytes):
            return

        existing = existing_bytes.decode("utf-8", errors="replace")
        prefix = "" if not existing else ("\n" if existing.endswith(("\n", "\r")) else "\n\n")
        addition = (
            f"{prefix}# JiuwenSwarm runtime file operation logs\n.agent_history/\n"
        ).encode("utf-8")
        try:
            gitignore_path.write_bytes(existing_bytes + addition)
        except OSError as exc:
            logger.warning(
                "[JiuWenSwarmDeepAdapter] ensure .agent_history gitignore failed: %s",
                exc,
            )

    @staticmethod
    def _gitignore_covers_agent_history(content: bytes) -> bool:
        """Return True if .gitignore content already ignores .agent_history/.

        Recognizes equivalent forms such as ``.agent_history``,
        ``.agent_history/``, ``.agent_history/*``, ``.agent_history/**``,
        ``.agent_history/**/*``, ``**/.agent_history`` and combinations
        thereof, so that the rule is idempotent across pre-existing project
        configurations.
        """
        text = content.decode("utf-8", errors="replace")
        for raw_line in text.splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#"):
                continue
            # Skip negation rules; they re-include paths rather than ignore
            # the directory.
            if line.startswith("!"):
                continue
            # Strip leading glob prefix like `**/`.
            if line.startswith("**/"):
                line = line[3:]
            # Split into segments. The rule covers `.agent_history` if the
            # first segment matches and any following segments are wildcards
            # that target the directory contents.
            segments = [seg for seg in line.split("/") if seg]
            if not segments or segments[0] != ".agent_history":
                continue
            if all(seg in ("*", "**") for seg in segments[1:]):
                return True
        return False

    async def load_user_rails(self) -> None:
        """动态加载用户自定义的 Rail 扩展."""
        try:
            manager = get_rail_manager()

            # 设置 agent 实例到 rail_manager，用于热更新
            manager.set_agent_instance(self._instance)

            extensions = manager.get_extensions()

            # 只加载配置中启用的 rail 扩展
            for ext in extensions:
                if ext["enabled"]:
                    try:
                        await manager.hot_reload_rail(ext["name"], True)
                    except Exception as e:
                        logger.error(
                            "[JiuWenSwarmDeepAdapter] 用户 Rail 扩展加载失败: %s, 错误: %s",
                            ext["name"],
                            e,
                        )
        except Exception as e:
            logger.error("[JiuWenSwarmDeepAdapter] 加载用户 Rail 扩展时发生错误: %s", e)

    async def _apply_reload_config_snapshot(
        self,
        config_base: dict[str, Any] | None,
        env_overrides: dict[str, Any] | None,
    ) -> dict[str, Any]:
        """Refresh the cached config snapshot shared by every reload path.

        Args:
            config_base: Optional full config snapshot; read from disk when None.
            env_overrides: Optional environment variable delta applied first; a
                None value removes the variable.

        Returns:
            The normalized config snapshot that was cached on this adapter.
        """
        clear_config_cache()
        # 清 MemoryRail 实际使用的 openjiuwen lite INDEX_CACHE（而非仓内并行实现的那份），
        # 并 close 旧实例（db 连接 / watchdog observer / 定时任务），使下次
        # init_memory_manager_async 用最新 embedding_config 创建新 manager + 新 provider。
        try:
            from openjiuwen.core.memory.lite.manager import aclose_memory_manager_cache

            await aclose_memory_manager_cache()
        except Exception as e:
            logger.warning(
                "[JiuWenSwarmDeepAdapter] aclose openjiuwen memory cache failed: %s", e
            )

        if env_overrides is not None:
            if not isinstance(env_overrides, dict):
                raise TypeError("env_overrides must be a dict when provided")
            for env_key, env_value in env_overrides.items():
                if env_value is None:
                    os.environ.pop(str(env_key), None)
                else:
                    os.environ[str(env_key)] = str(env_value)

        if config_base is None:
            config_base = get_config()
        elif not isinstance(config_base, dict):
            raise TypeError("config_base must be a dict when provided")
        else:
            config_base = resolve_env_vars(config_base)

        self._config_base_cache = config_base.copy()
        self._refresh_multimodal_configs(config_base)
        self._config_cache = config_base.get("react", {}).copy()
        return config_base

    async def _fan_out_reload_to_session_adapters(
        self,
        config_base: dict[str, Any],
        env_overrides: dict[str, Any] | None,
        target_sid: str | None,
    ) -> None:
        """Cascade a config reload to the live per-session adapters.

        No-op on a session-scoped adapter, which owns no children.

        Args:
            config_base: Normalized config snapshot to hand to the children.
            env_overrides: Environment variable delta passed through unchanged.
            target_sid: When set, only that session is reloaded eagerly; when
                None, every session adapter is marked stale for lazy reload.
        """
        if self._is_session_scoped_adapter:
            return
        if not target_sid:
            self._mark_session_adapters_stale_for_reload(config_base, env_overrides)
            return
        for session_id, adapter in self._iter_session_adapters_for_reload(target_sid):
            try:
                await adapter.reload_agent_config(
                    config_base,
                    env_overrides,
                    target_session_id=target_sid,
                )
            except Exception as exc:
                logger.warning(
                    "[JiuWenSwarmDeepAdapter] session adapter reload failed: session_id=%s error=%s",
                    session_id,
                    exc,
                )
            else:
                self._session_adapter_versions[session_id] = self._session_adapter_config_version
                self._session_adapter_reload_failures.pop(session_id, None)

    async def reload_agent_config(
        self,
        config_base: dict[str, Any] | None = None,
        env_overrides: dict[str, Any] | None = None,
        target_session_id: str | None = None,
    ) -> None:
        """从 config.yaml 重新加载配置，通过 DeepAgent.configure() 热更新当前实例（不新建 DeepAgent）。

        DeepAgent.configure() 现在自动处理 rail 生命周期：保留旧已注册 rails 的注销上下文，
        并在下次 _ensure_initialized() 时先卸载旧回调，再注册新的 rails。

        Args:
            config_base: 可选的完整配置快照；传入时优先使用它而不是读取本地 config.yaml。
            env_overrides: 可选的环境变量增量；仅覆盖请求中出现的 key。
            target_session_id: 可选的目标 session id；传入时仅级联热更新该 session adapter。
        """
        target_sid = str(target_session_id or "").strip() or None
        if self._is_session_scoped_adapter and target_sid:
            own_sid = self._session_adapter_key(self._parent_session_id)
            if own_sid != self._session_adapter_key(target_sid):
                logger.debug(
                    "[JiuWenSwarmDeepAdapter] skip scoped reload for unrelated session: target=%s self=%s",
                    target_sid,
                    own_sid,
                )
                return
        if self._instance is None:
            if self._is_session_scoped_adapter:
                raise RuntimeError("JiuWenSwarmDeepAdapter 未初始化，请先调用 create_instance()")
            # Root adapter whose lazily-built DeepAgent nobody has needed yet:
            # it has nothing of its own to reconfigure, but the cached config
            # snapshot still has to move forward and the live session adapters
            # still have to be reloaded.
            config_base = await self._apply_reload_config_snapshot(config_base, env_overrides)
            await self._fan_out_reload_to_session_adapters(config_base, env_overrides, target_sid)
            logger.info(
                "[JiuWenSwarmDeepAdapter] 配置已热更新（root 实例未构建，仅刷新缓存并级联 session adapter）"
            )
            return

        config_base = await self._apply_reload_config_snapshot(config_base, env_overrides)
        config = self._config_cache.copy()

        model = self._create_model(config_base)
        if self._is_session_scoped_adapter:
            await self._try_init_a2x_client(config_base, reload=True)
            self._sync_a2x_runtime_state()
        self._agent_name = self._instance_overrides.get("agent_name", config.get("agent_name", "main_agent"))
        agent_card = AgentCard(name=self._agent_name, id=_AGENT_CARD_ID)
        self._sync_multimodal_tools_for_runtime()
        self._sync_paid_search_tool_for_runtime()
        self._sync_symphony_tools_for_runtime(config_base)
        self._sync_skill_retrieval_tools_for_runtime(config_base)
        await self._sync_skill_retrieval_prompt_rail_for_runtime(config_base)

        if not self._filesystem_rail_enabled_for_profile() and self._filesystem_rail is not None:
            try:
                await self._instance.unregister_rail(self._filesystem_rail)
            except Exception as exc:
                logger.warning(
                    "[JiuWenSwarmDeepAdapter] ACP filesystem rail unregister failed: %s", exc
                )
            self._filesystem_rail = None

        # Remove disabled legacy rails before rebuilding subagents/configuration.
        await self._handle_memory_rail_by_config(self._last_mode or "agent")
        rails_list = self._get_current_agent_rails(config, config_base)

        # 加载用户自定义的 Rail 扩展
        await self.load_user_rails()

        deep_cfg = self._make_deep_agent_config(
            model=model,
            config=config,
            config_base=config_base,
            agent_card=agent_card,
            tool_cards=self._tool_cards if self._tool_cards else [],
            rails=rails_list,
        )
        omitted_fields, reload_fingerprints = self._omit_unchanged_reload_fields(deep_cfg)
        try:
            self._instance.configure(deep_cfg)
        finally:
            self._restore_omitted_reload_fields(deep_cfg, omitted_fields)
        if "system_prompt" not in omitted_fields:
            # 装配生命周期点位：prompt 重建后扩展重挂（专家按当前绑定重挂）
            self._install_structured_static_prompt_sections()
            await run_assembly_hooks(AssemblyPoint.AFTER_PROMPT_REBUILD, self)
        self._commit_reload_fingerprints(reload_fingerprints)
        self._sync_active_evolution_review_agent_after_reload()

        await self._sync_mcp_servers_for_runtime(config_base, tag="agent.reload")

        await self._fan_out_reload_to_session_adapters(config_base, env_overrides, target_sid)

        # External providers must also follow hot-reloaded configuration.
        try:
            await self._handle_external_memory_rail_by_config()
        except Exception as e:
            logger.warning(
                "[JiuWenSwarmDeepAdapter] memory rail refresh on reload failed: %s", e
            )

        logger.info("[JiuWenSwarmDeepAdapter] 配置已热更新（configure），未重启进程")

    @staticmethod
    def _bind_runtime_cron_context(
        *,
        channel_id: str | None,
        session_id: str | None,
        metadata: dict[str, Any] | None,
        request_id: str | None,
        mode: str | None,
        project_dir: str | None = None,
    ) -> _RuntimeCronContextTokens:
        from openjiuwen.core.sys_operation.shell_process_registry import (
            set_shell_session_id,
        )

        normalized_channel = str(channel_id or "").strip() or CronTargetChannel.WEB.value
        normalized_mode = str(mode).strip() if isinstance(mode, str) and mode.strip() else None
        normalized_metadata = dict(metadata) if isinstance(metadata, dict) else None
        if normalized_metadata is None:
            normalized_metadata = {}
        if isinstance(request_id, str) and request_id.strip():
            normalized_metadata["request_id"] = request_id.strip()
        # cron 普通模式执行时 channel_id 是内部标识 "__cron__"（隔离执行会话），
        # 真实推送渠道由 scheduler 通过 metadata["targets"] 下发（= job.targets，
        # 与 cron 文本结果推送到同一批渠道）。这里归一为真实渠道，供 send_file
        # 等按渠道开关的工具注册判定，并作为文件推送的 channel_id。
        if normalized_channel == "__cron__":
            cron_targets = str(normalized_metadata.get("targets") or "").strip()
            if cron_targets:
                normalized_channel = cron_targets

        session_metadata: dict[str, Any] = {}
        if isinstance(session_id, str) and session_id.strip():
            try:
                from jiuwenswarm.server.runtime.session.session_metadata import (
                    get_session_metadata,
                )

                loaded_metadata = get_session_metadata(session_id.strip(), cache_bust=True)
                if isinstance(loaded_metadata, dict):
                    session_metadata = loaded_metadata
            except Exception as exc:  # noqa: BLE001
                logger.debug(
                    "[JiuWenSwarmDeepAdapter] failed to load session metadata for cron context: %s",
                    exc,
                )
        # 注入 project_dir 供 cron tool 路由解析任务归属项目（设计文档 §5.1）
        if isinstance(project_dir, str) and project_dir.strip():
            normalized_metadata.setdefault("project_dir", project_dir.strip())
        for key in ("project_id", "project_dir", "work_mode"):
            value = normalized_metadata.get(key)
            if isinstance(value, str) and value.strip():
                continue
            session_value = session_metadata.get(key)
            if isinstance(session_value, str) and session_value.strip():
                normalized_metadata[key] = session_value.strip()
        return _RuntimeCronContextTokens(
            channel=_CRON_TOOL_CHANNEL_ID.set(normalized_channel),
            session=_CRON_TOOL_SESSION_ID.set(session_id),
            metadata=_CRON_TOOL_METADATA.set(normalized_metadata),
            mode=_CRON_TOOL_MODE.set(normalized_mode),
            bound=_CRON_TOOL_BOUND.set(True),
            shell=set_shell_session_id(session_id),
        )

    @staticmethod
    def _reset_runtime_cron_context(
        tokens: _RuntimeCronContextTokens,
    ) -> None:
        from openjiuwen.core.sys_operation.shell_process_registry import (
            reset_shell_session_id,
        )

        reset_shell_session_id(tokens.shell)
        _CRON_TOOL_BOUND.reset(tokens.bound)
        _CRON_TOOL_MODE.reset(tokens.mode)
        _CRON_TOOL_METADATA.reset(tokens.metadata)
        _CRON_TOOL_SESSION_ID.reset(tokens.session)
        _CRON_TOOL_CHANNEL_ID.reset(tokens.channel)

    async def _update_rails_for_mode(self, mode: str) -> None:
        """装配 agent 模式 rails。

        plan / fast 已合并为单一 ``agent`` 模式：统一挂载 plan 档能力
        （TaskPlanning / Subagent / 演进 rail 等），记忆固定为被动模式，
        不再按子模式分叉。历史 ``agent.plan`` / ``agent.fast`` 归一到此路径。
        """
        self._last_mode = mode
        await self._update_agent_rails()

    @staticmethod
    def _user_interaction_rail_attribute() -> str:
        return "_ask_user_rail"

    async def _set_user_interaction_enabled(self, enabled: bool) -> None:
        """Expose ``ask_user`` only when the requesting client can answer it.

        xiaoyi 渠道按端侧版本/设备类型分流（_xiaoyi_interaction_supported）：
        app_ver 达到对应门限（元组比较）时选项卡可渲染可回答（gateway 侧
        文本/PermissionReply 兜底），不再强制关闭；低于门限（或未上报）
        维持强制关闭，与已发旧端侧行为一致。
        """
        if self._is_xiaoyi_channel() and not self._xiaoyi_interaction_supported():
            enabled = False
        attr_name = self._user_interaction_rail_attribute()
        rail = getattr(self, attr_name, None)
        if enabled:
            if rail is None:
                rail = self._build_structured_ask_user_rail()
                if rail is not None:
                    await self._instance.register_rail(rail)
                    setattr(self, attr_name, rail)
                    logger.info(
                        "[JiuWenSwarmDeepAdapter] StructuredAskUserRail enabled "
                        "for interactive request"
                    )
            return

        if rail is not None:
            await self._instance.unregister_rail(rail)
            setattr(self, attr_name, None)
            logger.info(
                "[JiuWenSwarmDeepAdapter] StructuredAskUserRail disabled "
                "for non-interactive request"
            )

    async def _set_permission_rail_enabled(self, enabled: bool) -> None:
        """按 xiaoyi 手机端版本动态挂/摘 PermissionInterruptRail。

        与 _set_user_interaction_enabled 同构（状态经 None 性表达）：
        - enabled=False：已注册则 unregister 并置 None（旧版手机端不参与
          审批交互，工具权限走 harness 默认策略，与装配期剥离语义一致）；
          unregister 失败保留引用，下轮请求重试，防止 rail 悬挂在实例上。
        - enabled=True：None 时经 _update_permission_rail 按当前配置补建并
          注册；已挂载（装配期注册）则 no-op。
        仅 xiaoyi 渠道调用（_update_runtime_config 分流），其他渠道的
        permission rail 不受影响。
        """
        rail = getattr(self, "_permission_rail", None)
        if enabled:
            if rail is None:
                # code 子类不经 deep create_instance 设 _config_base_cache，getattr 兜底
                self._update_permission_rail(getattr(self, "_config_base_cache", None))
                rail = self._permission_rail
                if rail is not None:
                    await self._instance.register_rail(rail)
                    logger.info(
                        "[JiuWenSwarmDeepAdapter] PermissionInterruptRail enabled "
                        "for interactive xiaoyi request"
                    )
            return
        if rail is not None:
            try:
                await self._instance.unregister_rail(rail)
            except Exception:
                logger.warning(
                    "[JiuWenSwarmDeepAdapter] permission_rail unregister failed, "
                    "will retry on next request",
                    exc_info=True,
                )
                return
            self._permission_rail = None
            logger.info(
                "[JiuWenSwarmDeepAdapter] PermissionInterruptRail disabled for "
                "xiaoyi app_ver (ask_user tabs unsupported)"
            )

    async def _update_agent_rails(self) -> None:
        """agent 模式：注册 agent 专属 rails（原 plan 档能力并集）。"""
        if self._task_planning_rail is None:
            self._task_planning_rail = self._build_task_planning_rail()
            if self._task_planning_rail is not None:
                await self._instance.register_rail(self._task_planning_rail)
                logger.info("[JiuWenSwarmDeepAdapter] TaskPlanningRail registered for agent mode")
        if self._todo_progress_rail is None:
            self._todo_progress_rail = self._build_todo_progress_rail("agent")
            if self._todo_progress_rail is not None:
                await self._instance.register_rail(self._todo_progress_rail)
                logger.info("[JiuWenSwarmDeepAdapter] TodoProgressRail registered for agent mode")
        # xiaoyi 渠道版本未达门限的会话不注册（_set_user_interaction_enabled
        # 同步摘除兜底），避免每请求"注册→摘除"震荡；其余渠道不受影响。
        if self._ask_user_rail is None and self._xiaoyi_interaction_supported():
            self._ask_user_rail = self._build_structured_ask_user_rail()
            if self._ask_user_rail is not None:
                await self._instance.register_rail(self._ask_user_rail)
                logger.info("[JiuWenSwarmDeepAdapter] StructuredAskUserRail registered for agent mode")
        # 卸载 multi-session 工具
        for existing in list(self._instance.ability_manager.list() or []):
            if getattr(existing, "name", "").startswith(
                ("session_new", "session_cancel", "session_list")
            ):
                self._instance.ability_manager.remove(existing.name)
        # agent 模式，根据config选择是否注册或者卸载memory rail（固定被动记忆）
        await self._handle_memory_rail_by_config("agent")
        # 外接记忆 rail（mode-independent，注册一次，跨 reload 持久）
        await self._handle_external_memory_rail_by_config()
        # 上下文 rail
        context_enabled = self._config_cache.get("context_engine_config", {}).get("enabled", False)

        if self._context_assemble_rail is None or self._context_assemble_mode != "agent":
            if self._context_assemble_rail is not None:
                await self._instance.unregister_rail(self._context_assemble_rail)
                self._context_assemble_rail = None
            self._context_assemble_rail = _build_context_assemble_rail()
            self._context_assemble_mode = "agent"
            await self._instance.register_rail(self._context_assemble_rail)
            logger.info(
                "[JiuWenSwarmDeepAdapter] %s registered for agent mode", "ContextAssembleRail"
            )

        # ContextProcessorRail
        if context_enabled:
            if self._context_processor_rail is None:
                self._context_processor_rail = _build_context_processor_rail(self._config_cache)
                if self._context_processor_rail is not None:
                    await self._instance.register_rail(self._context_processor_rail)
                    logger.info(
                        "[JiuWenSwarmDeepAdapter] ContextProcessorRail registered for agent mode"
                    )
        else:
            if self._context_processor_rail is not None:
                await self._instance.unregister_rail(self._context_processor_rail)
                self._context_processor_rail = None
                logger.info(
                    "[JiuWenSwarmDeepAdapter] ContextProcessorRail unregistered for agent mode (disabled)"
                )

        # SkillEvolutionRail runtime configure creates/reuses and registers its rail set.
        evolution_enabled = self._config_cache.get("evolution", {}).get("enabled", False)
        if evolution_enabled:
            await self._ensure_active_evolution_rails_registered()
        else:
            # evolution disabled: unregister if exists
            if self._skill_evolution_rail is not None:
                await self._instance.unregister_rail(self._skill_evolution_rail)
                self._skill_evolution_rail = None
                logger.info("[JiuWenSwarmDeepAdapter] SkillEvolutionRail unregistered (evolution.enabled=false)")

        # SkillCreateRail
        skill_create_enabled = get_skill_create_enabled(self._config_cache)
        if skill_create_enabled:
            # Warn if task_loop is disabled
            deep_config = getattr(self._instance, "deep_config", None) if self._instance else None
            if deep_config is not None:
                if not deep_config.enable_task_loop:
                    logger.warning(
                        "[JiuWenSwarmDeepAdapter] skill_create=true requires task_loop mode, "
                        "but enable_task_loop=False. SkillCreateRail may not function properly."
                    )
            if self._skill_create_rail is None:
                self._skill_create_rail = self._build_skill_create_rail(self._config_cache)
            if self._skill_create_rail is not None:
                await self._instance.register_rail(self._skill_create_rail)
                logger.info("[JiuWenSwarmDeepAdapter] SkillCreateRail registered for agent mode")
        else:
            # skill_create disabled: unregister if exists
            if self._skill_create_rail is not None:
                await self._instance.unregister_rail(self._skill_create_rail)
                self._skill_create_rail = None
                logger.info("[JiuWenSwarmDeepAdapter] SkillCreateRail unregistered (skill_create=false)")

    @staticmethod
    def _acp_runtime_tools_enabled(
        request_metadata: dict[str, Any] | None,
    ) -> tuple[bool, bool]:
        caps = (
            dict(request_metadata.get("acp_client_capabilities") or {})
            if isinstance(request_metadata, dict)
            else {}
        )
        logger.info(
            "[ACP] _acp_runtime_tools_enabled: metadata_keys=%s caps=%s",
            list((request_metadata or {}).keys()),
            caps,
        )

        fs_raw = caps.get("fs")
        if fs_raw is True:
            fs_enabled = True
        elif isinstance(fs_raw, dict):
            fs_enabled = bool(fs_raw.get("readTextFile") or fs_raw.get("writeTextFile"))
        else:
            fs_enabled = False

        terminal_raw = caps.get("terminal")
        if terminal_raw is True:
            terminal_enabled = True
        elif isinstance(terminal_raw, dict):
            terminal_enabled = bool(
                terminal_raw.get("create")
                or terminal_raw.get("output")
                or terminal_raw.get("waitForExit")
                or terminal_raw.get("release")
            )
        else:
            terminal_enabled = False

        return fs_enabled, terminal_enabled

    async def _update_tools_for_mode(
        self, mode: str, session_id: str | None, request_id: str | None
    ) -> None:
        """multi-session 工具装配。

        plan / fast 合并为单一 ``agent`` 模式后，多会话工具
        （session_new / session_cancel / session_list）不再注册：
        清理任何遗留的 session_* 工具后返回。
        """
        # 清理历史遗留的 multi-session 工具（旧 agent.fast 会话切换而来）
        try:
            for existing in list(self._instance.ability_manager.list() or []):
                if getattr(existing, "name", "").startswith(
                    ("session_new", "session_cancel", "session_list")
                ):
                    self._instance.ability_manager.remove(existing.name)
        except Exception as exc:
            logger.debug("[JiuWenSwarmDeepAdapter] 清理 multi-session 工具失败: %s", exc)

    def _ensure_cron_tools_registered(self, session_id: str | None) -> None:
        """Register this agent's cron tools once, rebuilding only when they change.

        The tool instances carry no per-request state: their context object and
        owner id are fixed for the adapter's lifetime, and the target channel is
        read from a contextvar at call time (see ``_bind_runtime_cron_context``).
        Only the language is baked into the instances, so that is the whole
        rebuild condition. Registering them per request instead re-bound eight
        ids in the process-global resource manager every turn, each one a
        remove + add pair that logged a refresh warning.

        Args:
            session_id: Session the current turn belongs to. Heartbeat and cron
                sessions drive the scheduler themselves and get no cron tools.
        """
        if session_id is not None and session_id.startswith(("heartbeat", "cron", "__cron__")):
            # 单 agent 模式的 cron 执行会话 id 形如 "__cron___{ts}_{hex}"（warm pool
            # 以 channel_id="__cron__" 作前缀生成，见 agent_warm_pool._new_session_id），
            # 此前只判 "cron" 前缀会漏掉它。且 agent 实例跨会话共享：普通会话注册过的
            # cron 工具须在此主动摘除，否则执行中的模型仍能调 cron 工具，
            # 把任务描述里"每天/每周…"等字样再建一遍定时任务。
            self._remove_registered_cron_tools()
            return
        language = self._resolve_runtime_language()
        registered_names = {
            getattr(existing, "name", "")
            for existing in (self._instance.ability_manager.list() or [])
        }
        # The language fingerprint alone is not enough: rebuilding the agent (a
        # skill or plugin install re-runs ``create_instance``) hands this adapter
        # a fresh, empty AbilityManager while the fingerprint still reads as
        # registered, which would silently drop the cron tools for good.
        if self._cron_tools_registered_language == language and (registered_names & _CRON_TOOL_NAMES):
            return
        try:
            cron_tools = self._build_cron_tools()
            if not cron_tools:
                return
            for existing in list(self._instance.ability_manager.list() or []):
                if getattr(existing, "name", "") in _CRON_TOOL_NAMES:
                    self._instance.ability_manager.remove(existing.name)
            for cron_tool in cron_tools:
                self._register_agent_owned_tool(cron_tool, self._tool_owner_id())
                self._instance.ability_manager.add(cron_tool.card)
            self._cron_tools_registered_language = language
            logger.info(
                "[JiuWenSwarmDeepAdapter] %d cron tools registered: language=%s",
                len(cron_tools),
                language,
            )
        except Exception as exc:
            logger.error("[JiuWenSwarmDeepAdapter] 定时工具注册失败: %s", exc)

    def _remove_registered_cron_tools(self) -> None:
        """摘除共享 agent 实例上已注册的 cron 工具。

        调度器自驱会话（heartbeat / "cron_" / "__cron__" 前缀）不携带 cron 工具；
        agent 实例跨会话复用，普通会话注册的工具会残留到 cron 执行现场，必须
        主动移除。注册指纹同步复位，让后续普通会话走常规路径重新注册。
        """
        try:
            registered = [
                existing
                for existing in (self._instance.ability_manager.list() or [])
                if getattr(existing, "name", "") in _CRON_TOOL_NAMES
            ]
            if not registered:
                return
            for existing in registered:
                self._instance.ability_manager.remove(existing.name)
            self._cron_tools_registered_language = None
            logger.info(
                "[JiuWenSwarmDeepAdapter] %d cron tools removed for scheduler-owned session",
                len(registered),
            )
        except Exception as exc:
            logger.error("[JiuWenSwarmDeepAdapter] 定时工具移除失败: %s", exc)

    async def _update_session_tools(
        self,
        session_id: str | None,
        request_id: str | None,
        channel_id: str | None = None,
        request_metadata: dict[str, Any] | None = None,
    ) -> None:
        """刷新每请求相关的 cron / send_file / send_html_card / append_reference 工具运行时状态。

        工具实例只建一次。已注册后仍刷新 channel/metadata，供 A2A 使用本轮
        ``xiaoyi_task_id``。这次刷新在 ``_bind_runtime_cron_context`` 之前，
        工具线程看不见新 contextvar 时会读这份缓存，所以用调用方传入的本轮
        channel_id 与 request_metadata，不读刷新当时的 contextvar。
        """
        self._ensure_cron_tools_registered(session_id)

        # send_file 工具：由 channels.<channel>.send_file_allowed 控制。工具实例只建一次。
        # channel/metadata 取本轮请求，不取尚未绑定的 contextvar。
        config_base = get_config()
        channel = (
            str(channel_id or self._resolve_prompt_channel(session_id) or "web").strip() or "web"
        )
        metadata_for_tool = (
            dict(request_metadata) if isinstance(request_metadata, dict) else None
        )
        # cron 执行时 channel_id 是内部标识（如 "__cron__"），真实推送渠道在本轮
        # metadata.targets（= job.targets）。注册判定与文件推送都按真实渠道进行。
        if channel == "__cron__" and metadata_for_tool:
            cron_targets = str(metadata_for_tool.get("targets") or "").strip()
            if cron_targets:
                channel = cron_targets
        channel_for_tool = channel
        send_file_enabled = (
            config_base.get("channels", {}).get(channel, {}).get("send_file_allowed")
        )
        # web channel defaults to True, others default to False
        if send_file_enabled is None:
            send_file_enabled = (channel == "web")
        if send_file_enabled and request_id and session_id:
            already_registered = any(
                getattr(existing, "name", "").startswith("send_file_to_user")
                for existing in (self._instance.ability_manager.list() or [])
            )
            if not already_registered:
                self._send_file_toolkit = SendFileToolkit(
                    request_id=request_id,
                    session_id=session_id,
                    channel_id=channel_for_tool,
                    metadata=metadata_for_tool,
                    operation_provider=lambda: self._sys_operation,
                )
                for sf_tool in self._send_file_toolkit.get_tools():
                    self._register_agent_owned_tool(sf_tool, self._tool_owner_id())
                    self._instance.ability_manager.add(sf_tool.card)
            elif self._send_file_toolkit is not None:
                # request_id 不当 turn 源；只刷本轮 channel/metadata。
                self._send_file_toolkit.update_runtime_context(
                    request_id=request_id,
                    session_id=session_id,
                    channel_id=channel_for_tool,
                    metadata=metadata_for_tool,
                )

        # send_html_card：由 channels.<channel>.send_html_card_allowed 控制
        # 未配置时仅 xiaoyi 默认开启（H5 卡片仅小艺端消费）
        send_html_card_enabled = (
            config_base.get("channels", {}).get(channel, {}).get("send_html_card_allowed")
        )
        if send_html_card_enabled is None:
            send_html_card_enabled = (channel == "xiaoyi")
        if send_html_card_enabled and request_id and session_id:
            already_registered_html = any(
                getattr(existing, "name", "").startswith("send_html_card")
                for existing in (self._instance.ability_manager.list() or [])
            )
            if not already_registered_html:
                self._send_html_card_toolkit = SendHtmlCardToolkit(
                    request_id=request_id,
                    session_id=session_id,
                    channel_id=channel_for_tool,
                    metadata=metadata_for_tool,
                )
                for html_tool in self._send_html_card_toolkit.get_tools():
                    Runner.resource_mgr.add_tool(html_tool)
                    self._instance.ability_manager.add(html_tool.card)
            elif self._send_html_card_toolkit is not None:
                self._send_html_card_toolkit.update_runtime_context(
                    request_id=request_id,
                    session_id=session_id,
                    channel_id=channel_for_tool,
                    metadata=metadata_for_tool,
                )

        # xiaoyi_append_reference：desktop/xiaoyi 默认开启，其余渠道需显式配置。
        append_reference_enabled = resolve_append_reference_enabled(
            config_base, channel
        )
        if append_reference_enabled and request_id and session_id:
            already_registered_ref = any(
                getattr(existing, "name", "").startswith("xiaoyi_append_reference")
                for existing in (self._instance.ability_manager.list() or [])
            )
            if not already_registered_ref:
                self._append_reference_toolkit = XiaoyiAppendReferenceToolkit(
                    request_id=request_id,
                    session_id=session_id,
                    channel_id=channel_for_tool,
                    metadata=metadata_for_tool,
                )
                for ref_tool in self._append_reference_toolkit.get_tools():
                    self._register_agent_owned_tool(ref_tool, self._tool_owner_id())
                    self._instance.ability_manager.add(ref_tool.card)
            elif self._append_reference_toolkit is not None:
                self._append_reference_toolkit.update_runtime_context(
                    request_id=request_id,
                    session_id=session_id,
                    channel_id=channel_for_tool,
                    metadata=metadata_for_tool,
                )

    def _refresh_acp_runtime_tools(
        self,
        session_id: str | None,
        request_id: str | None,
        channel_id: str | None,
        request_metadata: dict[str, Any] | None,
    ) -> None:
        """Refresh ACP tools for the current request based on client capabilities."""
        acp_tool_names = (
            "read_text_file",
            "write_text_file",
            "create_terminal",
            "read_terminal_output",
            "wait_for_terminal_exit",
            "release_terminal",
        )
        if channel_id == "acp":
            for existing in list(self._instance.ability_manager.list() or []):
                if getattr(existing, "name", "") in _ACP_BLOCKED_DEFAULT_TOOL_NAMES:
                    self._instance.ability_manager.remove(existing.name)
        for existing in list(self._instance.ability_manager.list() or []):
            if getattr(existing, "name", "") in acp_tool_names:
                # ``remove_ability`` (not ``remove``) so the previous request's
                # instance also leaves the process-global resource manager
                # instead of piling up under a dead id.
                self._instance.ability_manager.remove_ability(existing.name)

        fs_enabled, terminal_enabled = self._acp_runtime_tools_enabled(request_metadata)
        has_runtime_capability = fs_enabled or terminal_enabled
        can_register_acp_runtime_tools = self._should_register_acp_runtime_tools(
            channel_id=channel_id,
            request_id=request_id,
            session_id=session_id,
            has_runtime_capability=has_runtime_capability,
        )
        if can_register_acp_runtime_tools:
            for tool in get_acp_output_tools(session_id=session_id, request_id=request_id):
                if tool.card.name in {"read_text_file", "write_text_file"}:
                    if not fs_enabled:
                        continue
                elif not terminal_enabled:
                    continue
                self._register_agent_owned_tool(tool, self._tool_owner_id())
                self._instance.ability_manager.add(tool.card)

        if channel_id == "acp":
            ability_names = sorted(self._collect_registered_ability_names())
            runtime_tool_candidates = (
                "read_text_file",
                "write_text_file",
                "create_terminal",
                "read_terminal_output",
                "wait_for_terminal_exit",
                "release_terminal",
            )
            acp_runtime_names = self._select_registered_runtime_tool_names(
                runtime_tool_candidates,
                ability_names,
            )
            logger.info(
                "[ACP] runtime tool snapshot: session_id=%s request_id=%s fs_enabled=%s terminal_enabled=%s "
                "acp_runtime_tools=%s ability_count=%d abilities=%s",
                session_id,
                request_id,
                fs_enabled,
                terminal_enabled,
                acp_runtime_names,
                len(ability_names),
                ability_names,
            )

    def _update_prompt_for_mode(self, mode: str, resolved_language: str) -> None:
        """同步 system_prompt_builder 的语言。"""
        if self._instance.system_prompt_builder is not None:
            self._instance.system_prompt_builder.language = resolved_language
        if self._instance.deep_config is not None:
            self._instance.deep_config.language = resolved_language

    def _seed_runtime_cwd(
        self, cwd: str | None = None, workspace: str | None = None
    ) -> None:
        """Seed Core's CwdState holder from the request/runtime cwd.

        ``workspace``: optional per-request workspace override. When set,
        becomes the workspace anchor for tools that read ``get_workspace()``
        (notably ``fs_operation``'s sandbox enforcement, which gates
        absolute-path writes by membership in the workspace tree). When
        unset, falls back to the agent's instance-level workspace.
        """
        workspace_root = str(
            workspace or self._workspace_dir or self._project_dir or os.getcwd()
        )
        runtime_cwd = str(cwd or "").strip()
        if not runtime_cwd or not os.path.isdir(runtime_cwd):
            runtime_cwd = str(self._project_dir or "").strip()
        if not runtime_cwd or not os.path.isdir(runtime_cwd):
            runtime_cwd = workspace_root
        init_cwd(runtime_cwd, project_root=workspace_root, workspace=workspace_root)

    @dataclass
    class _RuntimeConfig:
        """Per-request runtime config bundle for _update_runtime_config."""

        session_id: str | None = None
        mode: str = "agent"
        request_id: str | None = None
        channel_id: str | None = None
        request_metadata: dict[str, Any] | None = None
        trusted_dirs: list[str] | None = None
        cwd: str | None = None
        workspace: str | None = None
        project_dir: str | None = None
        supports_user_interaction: bool = True
        user_message_context: dict[str, Any] | None = None

    async def configure_session_runtime(
        self,
        *,
        session_id: str,
        channel_id: str,
        mode: str,
        project_dir: str | None = None,
    ) -> None:
        """Apply session-stable runtime state without request-bound capabilities."""
        await self._apply_runtime_config(
            self._RuntimeConfig(
                session_id=session_id,
                mode=mode,
                request_id=None,
                channel_id=channel_id,
                request_metadata=None,
                project_dir=project_dir,
                cwd=project_dir,
                workspace=project_dir,
                supports_user_interaction=True,
            ),
            bind_request=False,
        )

    async def _update_runtime_config(self, runtime_config: "_RuntimeConfig") -> None:
        """Register per-request tools for current agent execution.

        Runs on every turn and is the bulk of the ``prepare_ms`` reported when
        the message enters the runner, so each step is timed separately: the
        aggregate alone never says which one is slow. The breakdown is logged at
        INFO once the total crosses :data:`_SLOW_RUNTIME_CONFIG_MS`, at DEBUG
        otherwise, and in ``finally`` so a failing turn still reports how far it
        got.

        Args:
            runtime_config: Per-request runtime parameters for this turn.
        """
        await self._apply_runtime_config(runtime_config, bind_request=True)

    async def _apply_runtime_config(
        self,
        runtime_config: "_RuntimeConfig",
        *,
        bind_request: bool,
    ) -> None:
        if self._instance is None:
            raise RuntimeError("JiuWenSwarmDeepAdapter 未初始化，请先调用 create_instance()")

        stage_timer = StageTimer()
        try:
            await self._apply_runtime_config_stages(
                runtime_config,
                stage_timer,
                bind_request=bind_request,
            )
        finally:
            total_ms = stage_timer.total_ms()
            log_runtime_config_stages = _stage_breakdown_logger(
                total_ms, _SLOW_RUNTIME_CONFIG_MS
            )
            log_runtime_config_stages(
                "[AgentServer] runtime config applied: session_id=%s mode=%s total_ms=%.1f %s",
                runtime_config.session_id,
                runtime_config.mode,
                total_ms,
                stage_timer.render(),
            )

    async def _apply_runtime_config_stages(
        self,
        runtime_config: "_RuntimeConfig",
        stage_timer: StageTimer,
        *,
        bind_request: bool,
    ) -> None:
        """Run the per-request runtime setup, marking each stage as it completes.

        Split out of :meth:`_update_runtime_config` so the timing wrapper stays
        readable; the stage sequence itself is unchanged.

        Args:
            runtime_config: Per-request runtime parameters for this turn.
            stage_timer: Timer marked at each stage boundary.
        """
        task_workspace = (
            runtime_config.workspace
            or runtime_config.project_dir
            or self._project_dir
            or str(get_default_project_session_workspace_dir(runtime_config.session_id))
        )
        task_cwd = runtime_config.cwd or task_workspace
        # 工作空间落点取证：ws/link（xiaoyi 渠道）曾出现携带 workspace 但任务仍落在
        # 默认工作目录的争议——每轮记录实际播种值，日志即可定论。
        logger.info(
            "[RuntimeCwd] session=%s channel=%s task_workspace=%s task_cwd=%s",
            runtime_config.session_id,
            runtime_config.channel_id,
            task_workspace,
            task_cwd,
        )
        self._seed_runtime_cwd(task_cwd, workspace=task_workspace)
        resolved_language = self._resolve_runtime_language()
        resolved_channel = (
            str(
                runtime_config.channel_id
                or self._resolve_prompt_channel(runtime_config.session_id)
                or "web"
            ).strip()
            or "web"
        )
        stage_timer.mark("cwd_seed")

        if self._runtime_prompt_rail:
            # Language section (response language) must follow the user's
            # preferred language, not the office-mode "en" which only governs
            # system-prompt scaffolding (time/runtime/env sections).
            self._runtime_prompt_rail.set_language(self._resolve_output_language())
            self._runtime_prompt_rail.set_force_english(self._force_english_runtime_prompt)
            self._runtime_prompt_rail.set_channel(resolved_channel)
            self._runtime_prompt_rail.set_trusted_dirs(
                runtime_config.trusted_dirs if bind_request else None
            )
            self._runtime_prompt_rail.set_runtime_paths(
                cwd=task_cwd,
                project_dir=runtime_config.project_dir or self._project_dir,
            )
            self._runtime_prompt_rail.set_model_name(self._resolve_model_name())
            # Web / Desktop 单 agent 一律显示办公（agent）：前端路由过来的 code/design
            # canonical 不再泄露给 LLM。团队与 TUI/CLI/IM/cron 走原值（与 _adapter_mode_for_request
            # 改动一致）。仅影响 runtime_prompt_rail 显示标签，runtime_config.mode 本身
            # 不变（计费 trace / 会话 metadata / 项目分桶保持原行为）。
            from jiuwenswarm.common.mode_matrix import is_team_mode as _is_team_canonical
            _display_mode = (
                "agent" if runtime_config.channel_id in {"web", "desktop"}
                and not _is_team_canonical(runtime_config.mode)
                else runtime_config.mode
            )
            self._runtime_prompt_rail.set_mode(_display_mode)
            self._runtime_prompt_rail.set_session_id(runtime_config.session_id)
            # user_message_context 仅在 bind_request 时透传；session-stable 配置
            # 不应携带每请求的 source/timestamp/skills_to_use 等字段。
            self._runtime_prompt_rail.set_user_message_context(
                runtime_config.user_message_context if bind_request else None
            )
        if self._identity_rail:
            self._identity_rail.set_language(resolved_language)
            # 显式指定 IDENTITY.md 读取路径为全局 agent workspace（跨会话稳定），
            # 防止默认路径解析逻辑受 workspace 切换影响。
            try:
                from jiuwenswarm.common.utils import get_deepagent_identity_md_path
                self._identity_rail.set_identity_md_path(
                    str(get_deepagent_identity_md_path())
                )
            except Exception:
                logger.debug(
                    "[JiuWenSwarmDeepAdapter] set_identity_md_path failed",
                    exc_info=True,
                )
        if self._response_prompt_rail:
            self._response_prompt_rail.set_channel(resolved_channel)
        if isinstance(self._subagent_rail, BrowserTaskPromptRail):
            self._subagent_rail.set_channel(resolved_channel)
        # PermissionInterruptRail: per-request trusted_dirs/project_dir 注入，
        # 使这些子树的文件读写执行及目录内脚本直执行按 allow 处理。
        # 用 getattr 兼容绕过 __init__ 的测试构造（_permission_rail 仅在 rail 构建流程赋值）。
        if bind_request:
            await self._update_request_permission_rail(runtime_config.channel_id)
        permission_rail = getattr(self, "_permission_rail", None)
        if permission_rail is not None and bind_request:
            try:
                apply_permission_trusted_dirs(
                    permission_rail,
                    runtime_config.trusted_dirs,
                    runtime_config.project_dir or self._project_dir,
                )
            except Exception:
                logger.debug(
                    "[JiuWenSwarmDeepAdapter] permission_rail trusted_dirs update failed",
                    exc_info=True,
                )
        circuit_breaker_rail = getattr(self, "_circuit_breaker_rail", None)
        if circuit_breaker_rail is not None:
            circuit_breaker_rail.set_language(self._resolve_output_language())
        stage_timer.mark("rail_setters")

        # xiaoyi 端侧版本/设备类型首跑补记（会话 adapter 装配期尚不可知），
        # 必须在 rails 装配/交互开关之前——_update_agent_rails 与
        # _set_user_interaction_enabled 都按它分流（版本未达门限的会话不参与
        # AskUser 交互）。
        self._mark_xiaoyi_client_app_ver(runtime_config.request_metadata)

        self._schedule_runtime_state_write(
            mode=runtime_config.mode,
            language=self._resolve_output_language(),
            channel=resolved_channel,
            session_id=runtime_config.session_id,
            project_dir=runtime_config.project_dir
            or task_cwd
            or self._project_dir
            or str(get_default_project_session_workspace_dir(runtime_config.session_id)),
        )
        stage_timer.mark("runtime_state")

        await self._update_rails_for_mode(runtime_config.mode)
        stage_timer.mark("rails_for_mode")

        await self._set_user_interaction_enabled(runtime_config.supports_user_interaction)
        stage_timer.mark("user_interaction")

        # xiaoyi 渠道同步挂/摘 PermissionInterruptRail：版本未达门限的
        # 旧版端侧不参与审批交互（出站文本回退由 gateway 负责），rail 摘除
        # 与装配期剥离语义一致；支持时保持挂载（装配已注册则 no-op）。
        if self._is_xiaoyi_channel():
            await self._set_permission_rail_enabled(
                self._xiaoyi_interaction_supported()
            )
        stage_timer.mark("xiaoyi_permission_rail")

        await self._update_tools_for_mode(
            runtime_config.mode, runtime_config.session_id, runtime_config.request_id
        )
        stage_timer.mark("tools_for_mode")

        await self._update_session_tools(
            runtime_config.session_id,
            runtime_config.request_id,
            channel_id=runtime_config.channel_id,
            request_metadata=runtime_config.request_metadata,
        )
        stage_timer.mark("session_tools")

        if bind_request:
            self._refresh_acp_runtime_tools(
                runtime_config.session_id,
                runtime_config.request_id,
                runtime_config.channel_id,
                runtime_config.request_metadata,
            )

        stage_timer.mark("acp_tools")

        self._update_prompt_for_mode(runtime_config.mode, resolved_language)
        stage_timer.mark("prompt_for_mode")

        # 处理两种场景的记忆工具移除：
        # 1. 群聊数字分身模式（group_digital_avatar=True + avatar_mode=True）：移除写入工具，但保留读取工具
        # 2. 记忆完全禁用（enable_memory=False + group_digital_avatar=True + avatar_mode=True）：移除所有记忆工具（读取和写入）
        perm_ctx = TOOL_PERMISSION_CONTEXT.get() if bind_request else None
        if perm_ctx is not None:
            # 判断是否为群聊数字分身模式
            is_group_digital_avatar = perm_ctx.group_digital_avatar and perm_ctx.avatar_mode

            # 判断是否为记忆完全禁用（三个条件同时满足）
            should_disable_memory = (
                not perm_ctx.enable_memory
                and perm_ctx.group_digital_avatar
                and perm_ctx.avatar_mode
            )

            # 场景2：记忆完全禁用 - 移除所有记忆工具
            if should_disable_memory:
                _all_memory_tools = (
                    "write_memory",
                    "edit_memory",
                    "read_memory",
                    "memory_search",
                    "memory_get",
                )
                for tool_name in _all_memory_tools:
                    try:
                        self._instance.ability_manager.remove(tool_name)
                        logger.info("[JiuWenSwarmDeepAdapter] 记忆系统已禁用，移除 %s", tool_name)
                    except Exception:
                        pass
            # 场景1：群聊数字分身模式 - 只移除写入工具
            elif is_group_digital_avatar:
                for tool_name in ("write_memory", "edit_memory"):
                    try:
                        self._instance.ability_manager.remove(tool_name)
                        logger.info(
                            "[JiuWenSwarmDeepAdapter] 群聊模式下禁止写入记忆，移除 %s", tool_name
                        )
                    except Exception:
                        pass
            # 仅在旧本地记忆启用时恢复写入工具，避免绕过配置开关。
            elif (
                is_builtin_memory_enabled(runtime_config.mode, get_config())
            ):
                try:
                    from openjiuwen.core.memory.lite.memory_tools import (
                        get_decorated_tools as _get_sdk_memory_tools,
                    )

                    for tool in _get_sdk_memory_tools():
                        name = getattr(getattr(tool, "card", None), "name", "")
                        if name in ("write_memory", "edit_memory"):
                            self._instance.ability_manager.add(tool.card)
                except ImportError:
                    pass
        stage_timer.mark("memory_tools")

    @staticmethod
    def _should_register_acp_runtime_tools(
        channel_id: str | None,
        request_id: str | None,
        session_id: str | None,
        has_runtime_capability: bool,
    ) -> bool:
        if channel_id != "acp":
            return False
        if not request_id or not session_id:
            return False
        return has_runtime_capability

    async def start_interaction(self, session_id: str) -> None:
        """Bind a product Session and start this adapter's DeepAgent interaction loop.

        Public entry for the facade/session-pool path. A missing instance or
        failed readiness check propagates so the warm pool cannot publish a
        partially initialized slot.
        """
        if self._instance is None:
            raise RuntimeError("DeepAgent instance is not initialized")
        from openjiuwen.core.session.agent import create_agent_session

        # 先保证进程默认 checkpointer 是持久化 sqlite：Session 在创建时会绑定
        # 该默认实例，turn 结束的 save_contexts+commit 才真正落库。否则 Session
        # 可能绑定 in-memory checkpointer，重启后无法从 checkpointer 恢复压缩态，
        # warmup 只能回退到全量 history，触发重复压缩（本次闭环改造的写入侧保证）。
        await ensure_persistent_checkpointer()

        session = create_agent_session(
            session_id=session_id,
            card=getattr(self._instance, "card", None),
        )
        await session.pre_run(inputs={})
        await self._instance.start(session=session)
        if getattr(self._instance, "_interaction_started", True) is not True:
            raise RuntimeError(f"DeepAgent interaction did not become ready: {session_id}")
        logger.info(
            "[JiuWenSwarmDeepAdapter] start completed: session_id=%s",
            session_id,
        )

    async def prepare_session(
        self,
        *,
        session_id: str,
        channel_id: str,
        mode: str,
        project_dir: str | None = None,
    ) -> None:
        """Create a session child and apply stable runtime state without input."""
        adapter = await self._get_or_create_session_adapter(session_id)
        await adapter.configure_session_runtime(
            session_id=session_id,
            channel_id=channel_id,
            mode=mode,
            project_dir=project_dir,
        )

    async def stop_interaction(self) -> None:
        """Stop this adapter's DeepAgent interaction loop if it was started."""
        if self._instance is None:
            return
        await self._instance.stop()
        await self._close_task_groups(reason="adapter_stopped")

    async def _close_task_groups(self, session_id=None, *, reason):
        close = getattr(getattr(self, "_instance", None), "cancel_background_subtasks", None)
        if not callable(close):
            return None
        return await close(session_id, reason=reason)

    async def cleanup(self) -> None:
        """Release adapter-owned external runtime resources."""
        if not self._is_session_scoped_adapter:
            for adapter in list(self._session_adapters.values()):
                try:
                    await adapter.stop_interaction()
                    await adapter.cleanup()
                except Exception as exc:
                    logger.warning(
                        "[JiuWenSwarmDeepAdapter] session adapter cleanup failed: %s",
                        exc,
                    )
            self._session_adapters.clear()
            self._session_adapter_locks.clear()
            self._session_adapter_last_used.clear()
            self._session_adapter_versions.clear()
            self._session_adapter_reload_failures.clear()
        else:
            try:
                await self.stop_interaction()
            except Exception as exc:
                logger.warning(
                    "[JiuWenSwarmDeepAdapter] stop failed during cleanup: %s",
                    exc,
                )
            for session_id in list(self._dynamic_expert_rounds):
                await self._close_dynamic_expert_round(session_id)
            try:
                from jiuwenswarm.agents.harness.common.tools.send_file_to_user import (
                    clear_sent_files_for_session,
                )

                clear_sent_files_for_session(self._parent_session_id)
            except Exception as exc:
                logger.warning(
                    "[JiuWenSwarmDeepAdapter] send_file dedup cleanup failed: session_id=%s error=%s",
                    self._parent_session_id,
                    exc,
                )
        self._teardown_agent_owned_tools()
        self._release_sys_operations()
        # 取消未到期的延时重索引 task，避免 adapter cleanup 后仍有孤儿 task
        # 去触发 manager.sync（此时 rail/manager 可能已失效）。
        if self._memory_reindex_task is not None and not self._memory_reindex_task.done():
            self._memory_reindex_task.cancel()
        self._memory_reindex_task = None
        await self._close_a2x_client()

    def _teardown_agent_owned_tools(self) -> None:
        """Drop this agent's stateful tool registrations from the global resource manager.

        ``Runner.resource_mgr`` is process-global, so without this a disposed
        adapter leaves its per-agent tool instances behind: the next adapter
        re-registers over the stale ids (one refresh warning per tool) and the
        residual instances keep holding a stale SysOperation reference. Shared
        singletons and externally-scoped ids are left alone.
        """
        if self._instance is None:
            return
        ability_manager = getattr(self._instance, "ability_manager", None)
        if ability_manager is None:
            return
        try:
            ability_manager.teardown_tools()
        except Exception as exc:
            logger.warning(
                "[JiuWenSwarmDeepAdapter] agent tool teardown failed: %s", exc
            )

    def _collect_registered_ability_names(self) -> set[str]:
        ability_names: set[str] = set()
        for card in self._instance.ability_manager.list() or []:
            ability_name = str(getattr(card, "name", "") or "").strip()
            if ability_name:
                ability_names.add(ability_name)
        return ability_names

    @staticmethod
    def _select_registered_runtime_tool_names(
        runtime_tool_candidates: tuple[str, ...],
        ability_names: set[str],
    ) -> list[str]:
        selected_names: list[str] = []
        for name in runtime_tool_candidates:
            if name in ability_names:
                selected_names.append(name)
        return selected_names

    @staticmethod
    def _resolve_interrupt_session_id(session_id: str | None) -> str:
        return (session_id or "default").strip() or "default"

    @staticmethod
    def _entry_index_after_request(records: list[dict], request_id: str) -> int:
        """返回 records 中 request_id 最后一次出现之后的首条索引；未找到返回 -1。

        一轮在 history 里可能有多条记录（user / chat.final / tool_call / tool_result），
        全部属于同一次 commit 的基线；增量从它们之后开始。
        """
        last = -1
        for i, rec in enumerate(records):
            if not isinstance(rec, dict):
                continue
            if str(rec.get("request_id") or "") == str(request_id):
                last = i
        return last + 1 if last >= 0 else -1

    def _restore_live_context_session_ref(self, session_id: str, presess: Any = None) -> None:
        """复位 rewind 临时改写的活窗引用，且不影响 rewind 原有控制流。"""
        if (
            getattr(self, "_instance", None) is None
            or getattr(self._instance, "react_agent", None) is None
        ):
            return
        orig_session = (
            getattr(self._instance, "_interaction_session", None)
            or getattr(self._instance, "_loop_session", None)
        )
        if orig_session is None or orig_session is presess:
            return
        try:
            ctx_eng = self._instance.react_agent.context_engine
            live_ctx = ctx_eng.get_context(session_id=session_id)
            if (
                live_ctx is not None
                and hasattr(live_ctx, "set_session_ref")
                and getattr(live_ctx, "session_ref", orig_session) is not orig_session
            ):
                live_ctx.set_session_ref(orig_session)
        except Exception:
            logger.warning(
                "[JiuWenSwarmDeepAdapter] failed to restore live context session_ref "
                "after rewind session=%s",
                session_id,
                exc_info=True,
            )

    async def _rewind_history_fallback(
        self, session_id: str, reason: str, _presess: Any,
    ) -> None:
        """全量 history 重放降级路径；任何退出都恢复活窗 session 引用。"""
        try:
            if not await flush_history_writes_async():
                return
            records = await asyncio.to_thread(load_history_records, session_id)
            rebuilt = self._build_rewind_messages_for_model(
                records, preserve_truncated_history_summary=True,
            )
            _rebuilt_roles = [getattr(m, "role", "?") for m in rebuilt]
            _rebuilt_tool_calls = sum(
                len(getattr(m, "tool_calls", None) or []) for m in rebuilt
            )
            logger.info(
                "[JiuWenSwarmDeepAdapter] %s: rewind fallback full-history-replay "
                "roles=%s tool_calls=%d records=%d session=%s",
                reason, _rebuilt_roles, _rebuilt_tool_calls,
                len(records), session_id,
            )
            if not rebuilt:
                logger.info(
                    "[JiuWenSwarmDeepAdapter] %s: no recapworthy records on disk, "
                    "skip reload session=%s disk_records=%d",
                    reason, session_id, len(records),
                )
                return
            await self._write_rewind_context(
                session_id=session_id,
                reason=reason,
                messages=rebuilt,
                _presess=_presess,
            )
        finally:
            self._restore_live_context_session_ref(session_id, _presess)

    async def _write_rewind_context(
        self,
        *,
        session_id: str,
        reason: str,
        messages: list[Any],
        _presess: Any,
    ) -> None:
        """把重建好的 messages 写入预置 session 并同步原始 session。

        提取为独立函数供 checkpointer 拼接和全量回放两条路径共用。
        """
        ctx_eng = self._instance.react_agent.context_engine
        from openjiuwen.harness.schema.state import _SESSION_STATE_KEY
        try:
            _presess.update_state({"context": None})
            _presess.update_state({_SESSION_STATE_KEY: None})
        except Exception:
            pass
        _rewind_ctx = await ctx_eng.create_context(
            session=_presess, history_messages=messages,
        )
        if _rewind_ctx is not None and hasattr(_rewind_ctx, "load_state") and hasattr(_rewind_ctx, "context_id"):
            try:
                _rewind_ctx.load_state({_rewind_ctx.context_id(): {"messages": messages}})
            except Exception as _load_err:
                logger.warning(
                    "[JiuWenSwarmDeepAdapter] %s: 兜底写入 rewind context 失败 session=%s: %s",
                    reason, session_id, _load_err,
                )
        await ctx_eng.save_contexts(_presess)
        _orig_session = (
            getattr(self._instance, "_interaction_session", None)
            or getattr(self._instance, "_loop_session", None)
        )
        if _orig_session is not None and _orig_session is not _presess:
            try:
                await ctx_eng.save_contexts(_orig_session)
                logger.info(
                    "[JiuWenSwarmDeepAdapter] %s: rewind 上下文同步到原始 session=%s orig_id=%s history=%d",
                    reason, session_id, id(_orig_session), len(messages),
                )
            except Exception as _orig_err:
                logger.warning(
                    "[JiuWenSwarmDeepAdapter] %s: rewind 上下文同步原始 session 失败 session=%s: %s",
                    reason, session_id, _orig_err,
                )
        try:
            self._instance.save_state(_presess)
        except Exception:
            pass
        # rewind 完成，把活窗池 context 的 session_ref 复位回交互 session，
        # 避免后续不显式传 session 的写者（典型是压缩链路）被劫持到抛弃型 _presess。
        self._restore_live_context_session_ref(session_id, _presess)
        _presess._pre_run_done = True
        _rewind_key = self._resolve_interrupt_session_id(session_id)
        self._rewind_session[_rewind_key] = _presess
        logger.info(
            "[JiuWenSwarmDeepAdapter] %s: 预置 rewind session for next invoke "
            "session=%s key=%s history=%d",
            reason, session_id, _rewind_key, len(messages),
        )

    async def _prepare_rewind_session_for_next_invoke(
            self, session_id: str, *, reason: str = "error",
    ) -> None:
        """优先从 checkpointer 恢复压缩态 + history 尾部增量拼接，失败降级全量重放。

        当一轮对话因 cancel 或 model call failure（如 408 超时）中断时，
        checkpointer state 可能停留在上一轮成功结束时的状态。有活窗且无轮次
        指针时直接保留活窗，由下一轮原始交互 session 复用；否则从 checkpointer
        恢复压缩基线，再用时间/request_id 游标从 history 中定位增量起点，
        避免因全量重放 history.jsonl 导致压缩回退。游标未命中且活窗不可用时，
        才降级到全量重放。

        Args:
            session_id: 会话 ID。
            reason: 触发原因（用于日志），如 ``"cancel"`` 或 ``"error"``。
        """
        try:
            if self._instance is None or getattr(self._instance, "react_agent", None) is None:
                return
            ctx_eng = self._instance.react_agent.context_engine
            live_ctx = ctx_eng.get_context(session_id=session_id)
            live_baseline_msgs = list(live_ctx.get_messages()) if live_ctx is not None else []

            # ── 第一步：读取轮次游标；仅在确定拼接增量后恢复 checkpoint ──
            from openjiuwen.core.single_agent import create_agent_session
            _presess = create_agent_session(
                session_id=session_id, card=self._instance.card
            )
            await _presess.pre_run(inputs=None)
            last_rid = _presess.get_state("_last_committed_request_id")
            last_history_timestamp = _presess.get_state("_last_committed_history_timestamp")

            if not last_rid and live_baseline_msgs:
                # 活窗已含压缩态和后续增量。既不恢复旧 checkpoint，也不回写原 session，
                # 避免覆盖仍在运行的上下文。下一轮沿用原始交互 session 和该活窗，
                # 不预置不会被后续正常流程使用的临时 session。
                logger.info(
                    "[JiuWenSwarmDeepAdapter] %s: 复用活窗压缩基线 "
                    "session=%s history=%d",
                    reason, session_id, len(live_baseline_msgs),
                )
                return

            # ── 第二步：先用游标定位增量，避免 create_context 的恢复副作用污染活窗 ──
            # create_context 会复用池中活窗并用 checkpoint 整体替换消息，因此只有在
            # 确认需要拼接增量时才能恢复 checkpoint。
            if not await flush_history_writes_async():
                return
            records = await asyncio.to_thread(load_history_records, session_id)
            cut = self._entry_index_after_request(records, str(last_rid))
            use_live_baseline = False
            if isinstance(last_history_timestamp, (int, float)):
                timestamp_cut = None
                for index, record in enumerate(records):
                    timestamp = record.get("timestamp") if isinstance(record, dict) else None
                    if isinstance(timestamp, (int, float)) and timestamp <= last_history_timestamp:
                        timestamp_cut = index + 1
                if timestamp_cut is not None:
                    cut = timestamp_cut
                    # agent-core 在迭代边界同时保存 context 与 history 时间游标。
                    # 最新活窗与该游标同属当前迭代；checkpoint 可能因并发写入落后，
                    # 不能用它拼接此游标之后的增量，否则可能重复已有工具结果。
                    use_live_baseline = bool(live_baseline_msgs)
                else:
                    logger.info(
                        "[JiuWenSwarmDeepAdapter] %s: history timestamp cursor not found "
                        "→ fallback to request_id cursor and checkpoint baseline session=%s",
                        reason, session_id,
                    )
            if cut < 0:
                if live_baseline_msgs:
                    # 两个游标都不可用时，保留比全量回放更新的原活窗。
                    # 此分支位于 create_context 之前，活窗不会被旧 checkpoint 替换。
                    logger.info(
                        "[JiuWenSwarmDeepAdapter] %s: request_id=%s not found in history "
                        "→ preserve live baseline session=%s history=%d",
                        reason, str(last_rid)[:60], session_id, len(live_baseline_msgs),
                    )
                    return
                logger.info(
                    "[JiuWenSwarmDeepAdapter] %s: request_id=%s not found in history "
                    "→ fallback to full history replay session=%s",
                    reason, str(last_rid)[:60], session_id,
                )
                return await self._rewind_history_fallback(
                    session_id, reason, _presess,
                )

            await ctx_eng.create_context(session=_presess)
            baseline_ctx = ctx_eng.get_context(session_id=session_id)
            checkpoint_msgs = list(baseline_ctx.get_messages()) if baseline_ctx is not None else []
            baseline_msgs = live_baseline_msgs if use_live_baseline else checkpoint_msgs

            if not baseline_msgs:
                # 无基线（新会话或活窗池为空）→ 降级全量重放
                logger.info(
                    "[JiuWenSwarmDeepAdapter] %s: no checkpointer baseline "
                    "(msgs=%d last_rid=%s) → fallback to full history replay session=%s",
                    reason, len(baseline_msgs),
                    str(last_rid)[:60] if last_rid else "None", session_id,
                )
                return await self._rewind_history_fallback(
                    session_id, reason, _presess,
                )

            increment_records = records[cut:]
            if not increment_records:
                # 无增量：history 尾部与基线对齐，用基线即可
                logger.info(
                    "[JiuWenSwarmDeepAdapter] %s: no increment (cut=%d/%d) "
                    "→ using baseline only session=%s",
                    reason, cut, len(records), session_id,
                )
                merged = list(baseline_msgs)
            else:
                increment_msgs = self._build_rewind_messages_for_model(increment_records)
                merged = list(baseline_msgs) + increment_msgs
                logger.info(
                    "[JiuWenSwarmDeepAdapter] %s: checkpointer baseline %d + "
                    "history increment %d (%d records cut=%d) → merged %d "
                    "session=%s",
                    reason,
                    len(baseline_msgs),
                    len(increment_msgs),
                    len(increment_records),
                    cut,
                    len(merged),
                    session_id,
                )

            await self._write_rewind_context(
                session_id=session_id,
                reason=reason,
                messages=merged,
                _presess=_presess,
            )
        except Exception as exc:
            logger.warning(
                "[JiuWenSwarmDeepAdapter] %s: checkpointer rewind 构造失败 "
                "→ 降级全量重放 session=%s: %s",
                reason, session_id, exc,
            )
            try:
                _fallback_session = (
                    _presess if '_presess' in locals() else None
                )
                if _fallback_session is None:
                    from openjiuwen.core.single_agent import create_agent_session
                    _fallback_session = create_agent_session(
                        session_id=session_id, card=self._instance.card,
                    )
                    await _fallback_session.pre_run(inputs=None)
                return await self._rewind_history_fallback(
                    session_id, reason, _fallback_session,
                )
            except Exception as fallback_exc:
                logger.warning(
                    "[JiuWenSwarmDeepAdapter] %s: fallback 全量重放也失败 "
                    "session=%s: %s",
                    reason, session_id, fallback_exc,
                )
        finally:
            # 基线读取后的早退、降级和异常路径都必须解除临时 session 绑定。
            self._restore_live_context_session_ref(session_id)

    async def _stop_session_interrupt_work(
        self,
        session_id: str | None,
        *,
        intent: str,
        reset_for_new_task: bool = False,
    ) -> list[dict[str, Any]]:
        """Per-session teardown: rail abort, shell kill, cancelled tool collection."""
        sid = self._resolve_interrupt_session_id(session_id)
        cancelled_tasks = await self._cancel_session_agent_tasks(sid)
        task_group_summary = await self._close_task_groups(sid, reason=intent)
        cancelled_tool_results = self._collect_cancelled_tools_for_session(
            session_id,
            reset_for_new_task=reset_for_new_task,
            task_group_summary=task_group_summary,
        )
        try:
            from openjiuwen.core.sys_operation.shell_process_registry import (
                kill_shell_processes_for_session_tree,
            )

            killed = kill_shell_processes_for_session_tree(sid)
            if killed:
                logger.info(
                    "[JiuWenSwarmDeepAdapter] interrupt(%s): killed %d shell process(es) session=%s",
                    intent,
                    killed,
                    sid,
                )
        except Exception:
            logger.debug(
                "[JiuWenSwarmDeepAdapter] interrupt(%s): kill_shell_processes failed",
                intent,
                exc_info=True,
            )
        try:
            from jiuwenswarm.agents.harness.common.tools.background_notifier import (
                cleanup_background_tasks,
            )

            removed_tasks = await cleanup_background_tasks(sid)
            if removed_tasks:
                logger.info(
                    "[JiuWenSwarmDeepAdapter] interrupt(%s): removed %d background "
                    "task(s) session=%s",
                    intent,
                    removed_tasks,
                    sid,
                )
        except Exception:
            logger.debug(
                "[JiuWenSwarmDeepAdapter] interrupt(%s): background task cleanup failed",
                intent,
                exc_info=True,
            )
        if cancelled_tasks:
            logger.info(
                "[JiuWenSwarmDeepAdapter] interrupt(%s): cancelled %d agent task(s) session=%s",
                intent,
                cancelled_tasks,
                sid,
            )
        return cancelled_tool_results

    def _collect_cancelled_tools_for_session(
        self,
        session_id: str | None,
        *,
        reset_for_new_task: bool = False,
        task_group_summary: dict | None = None,
    ) -> list[dict[str, Any]]:
        """Abort rail checkpoints and collect in-flight tools for *session_id*.

        Does not cancel asyncio stream producer tasks — safe for interaction
        cancel, which must keep owning the round via ``cancel_round``.
        """
        if self._stream_event_rail is None:
            return []
        sid = self._resolve_interrupt_session_id(session_id)
        self._stream_event_rail.abort(session_id or sid)
        if task_group_summary is None:
            self._stream_event_rail.collect_cancelled_tool_updates(session_id or sid)
        else:
            self._stream_event_rail.collect_cancelled_tool_updates(session_id or sid, task_group_summary=task_group_summary)
        cancelled_tool_results = self._stream_event_rail.get_cancelled_tool_results(
            session_id or sid,
        )
        self._stream_event_rail.clear_cancelled_tool_results(session_id or sid)
        if reset_for_new_task:
            self._stream_event_rail.reset_for_new_task(session_id or sid)
        return cancelled_tool_results

    @staticmethod
    async def _append_cancelled_tools_to_history(
        request: AgentRequest,
        cancelled_tool_results: list[dict[str, Any]],
        target_request_id: str | None = None,
    ) -> None:
        """Persist cancelled tool results so refresh does not leave spinners."""
        if not cancelled_tool_results:
            return
        # 流可能已关闭、active_round 已清除；用 tool_call_id 从历史找原轮。
        records = []
        try:
            if request.session_id:
                if not target_request_id:
                    # active 已清除时确保原 tool_call 可见；不能在事件循环 join。
                    if not await flush_history_writes_async():
                        return
                records = await asyncio.to_thread(load_history_records, request.session_id)
        except Exception:
            logger.warning("failed to read cancelled tool history: session=%s",
                           request.session_id, exc_info=True)
        tool_requests: dict[str, str] = {}
        for record in records:
            tool_call = record.get("tool_call")
            if record.get("event_type") != "chat.tool_call" or not isinstance(tool_call, dict):
                continue
            call_id = tool_call.get("tool_call_id") or record.get("tool_call_id")
            rid = record.get("request_id")
            if isinstance(call_id, str) and isinstance(rid, str) and rid:
                tool_requests[call_id] = rid
        mode = (
            request.params.get("mode", "unknown")
            if isinstance(request.params, dict)
            else "unknown"
        )
        for tool_info in cancelled_tool_results:
            rid = tool_requests.get(tool_info.get("tool_call_id", "")) or target_request_id
            if not rid:
                # 不知道原轮时不能用中断 RPC 的 id 伪造一轮回复。
                logger.warning("cancelled tool history missing target: session=%s tool_call_id=%s",
                               request.session_id, tool_info.get("tool_call_id"))
                continue
            try:
                append_history_record(
                    session_id=request.session_id,
                    request_id=rid,
                    channel_id=request.channel_id,
                    role="assistant",
                    event_type="chat.tool_result",
                    content="",
                    timestamp=time.time(),
                    extra={
                        "tool_result": {
                            "tool_name": tool_info.get("tool_name", ""),
                            "tool_call_id": tool_info.get("tool_call_id", ""),
                            "result": tool_info.get("result", ""),
                            "status": tool_info.get("status", "error"),
                        },
                    },
                    mode=mode,
                )
            except Exception:
                logger.warning("failed to persist cancelled tool history: session=%s request_id=%s",
                               request.session_id, rid, exc_info=True)

    def _has_active_goal_round(self) -> bool:
        """Whether DeepAgent is currently executing a goal round.

        A goal round is a session-level persistent objective that must survive
        stray stream cancellations (``stream_cancel``) and ``chat.interrupt``.
        It is controlled exclusively via ``/goal pause | clear``, never by a
        generic abort — otherwise a new chat.send (which the frontend precedes
        with chat.interrupt cancel) would tear down the goal producer.
        """
        if self._instance is None:
            return False
        if not self._instance_interaction_started():
            return False
        active = self._instance.active_round
        return active is not None and getattr(active, "run_kind", None) == "goal"

    def _instance_interaction_started(self) -> bool:
        """Prefer the public ``interaction_started`` flag; fall back for older SDKs."""
        if self._instance is None:
            return False
        started = getattr(self._instance, "interaction_started", None)
        if isinstance(started, bool):
            return started
        return bool(getattr(self._instance, "_interaction_started", False))

    def _goal_record_is_active(self) -> bool:
        """Whether GoalRecord is ACTIVE (persistent objective still running).

        Unlike ``_has_active_goal_interaction``, this ignores an in-flight goal
        round.  Used when deciding whether to demote ``chat.final``: after user
        cancel/pause the record is no longer ACTIVE, so a terminal final must
        reach the frontend even while the aborted round is still unwinding.
        """
        if self._instance is None:
            return False
        manager = getattr(self._instance, "goal_manager", None)
        if manager is None:
            return False
        try:
            peek = getattr(manager, "peek", None)
            record = peek() if callable(peek) else manager.get_store().load()
        except Exception:
            logger.debug("[Goal] failed to inspect goal record status", exc_info=True)
            return False
        status = getattr(record, "status", None)
        status_value = getattr(status, "value", status)
        return status_value == "active"

    def _has_active_goal_interaction(self) -> bool:
        """Whether the shared DeepAgent still owns an active goal interaction."""
        if self._has_active_goal_round():
            return True
        return self._goal_record_is_active()

    def _should_demote_goal_intermediate_final(self) -> bool:
        """Whether an attempt-boundary ``chat.final`` must become intermediate.

        Demote only when GoalRecord is still ACTIVE **and** the text being
        closed belonged to a **goal** round.

        Prefer ``_stream_content_run_kind`` (stamped while forwarding deltas)
        over the live ``active_round``: a user-round final can still be in the
        queue after the scheduler has already started the next goal round.
        Falling back to ``_has_active_goal_round()`` covers goal attempts that
        emit a final with no prior delta on this consumer.
        """
        if not self._goal_record_is_active():
            return False
        content_kind = self._stream_content_run_kind
        if content_kind is not None:
            return content_kind == "goal"
        return self._has_active_goal_round()

    def _current_interaction_run_kind(self) -> str | None:
        if self._instance is None or not self._instance_interaction_started():
            return None
        active = self._instance.active_round
        if active is None:
            return None
        kind = getattr(active, "run_kind", None)
        if kind is None:
            return None
        return str(getattr(kind, "value", kind))

    def _begin_visible_chat_content(
        self, stream_is_user_originated: bool = False
    ) -> dict[str, Any] | None:
        """Stamp content provenance; inject a bubble-split final on user→goal.

        When the shared stream switches from user-round text to goal-round text
        without a terminal ``chat.final`` in between, emit an empty final so the
        frontend can ``stopStreaming`` and open a new bubble.

        ``stream_is_user_originated`` marks a *plain user chat* consumer stream
        (i.e. not a ``command.goal`` / attach-goal stream). Such a stream can be
        hijacked by a goal round **before** the user round emits its first
        visible token (slow first token + an early goal insert). In that timing
        ``prev`` is still ``None`` yet a boundary final is still required, so the
        goal answer opens its own bubble instead of merging into the (empty) user
        bubble. Non-user-originated streams keep the strict ``prev == "user"``
        rule so a pure goal stream never gets a spurious final at its head.
        """
        kind = self._current_interaction_run_kind()
        prev = self._stream_content_run_kind
        boundary: dict[str, Any] | None = None
        switched_from_user = prev == "user" and kind == "goal"
        hijacked_before_user_token = (
            stream_is_user_originated and kind == "goal" and prev is None
        )
        if switched_from_user or hijacked_before_user_token:
            boundary = {"event_type": "chat.final", "content": ""}
            self._stream_content_run_kind = None
        if kind is not None:
            self._stream_content_run_kind = kind
        return boundary

    def _adapt_goal_intermediate_final(self, parsed: dict | None) -> dict | None:
        if not isinstance(parsed, dict):
            return parsed
        if parsed.get("event_type") != "chat.final":
            return parsed
        if not self._should_demote_goal_intermediate_final():
            return parsed
        adapted = dict(parsed)
        adapted["event_type"] = "chat.delta"
        adapted["goal_intermediate"] = True
        return adapted

    def _should_emit_stream_end_chat_final(
        self,
        *,
        had_assistant_output: bool,
        emitted_terminal_chat_final: bool,
        emitted_ask_user_question: bool = False,
    ) -> bool:
        """Whether the host must synthesize a terminal ``chat.final``.

        pause→clear (and similar) cancels the in-flight goal round so the
        interaction iterator ends normally, but often without a model
        ``chat.final``. Gateway Goal streams also skip
        ``processing_status=false``.

        Emit even when no assistant tokens were forwarded yet: the frontend
        may already be ``isProcessing`` from goal.set before the first
        delta/reasoning arrives; without a final the stop control stays stuck.
        ``had_assistant_output`` is retained for call-site/tests but ignored.
        """
        del had_assistant_output  # intentionally unused; see docstring
        if emitted_terminal_chat_final or emitted_ask_user_question:
            return False
        return not self._goal_record_is_active()

    @staticmethod
    def _resolve_input_dispatch_mode(params: Any) -> InputDispatchMode | None:
        """Map host ``input_mode`` / ``runtime_mode`` onto OpenJiuwen dispatch mode.

        Missing or unknown values keep pre-Goal Gateway replace semantics
        (``None`` → OpenJiuwen default FOLLOW_UP boundary when idle).
        """
        if not isinstance(params, dict):
            return None
        input_mode = str(
            params.get("input_mode") or params.get("runtime_mode") or ""
        ).strip().lower()
        if input_mode == "follow_up":
            return InputDispatchMode.FOLLOW_UP
        if input_mode == "steer":
            return InputDispatchMode.STEER
        return None

    @staticmethod
    def _wants_attach_goal(params: Any) -> bool:
        return isinstance(params, dict) and params.get("attach_goal") is True

    @staticmethod
    def _should_parse_tui_goal_slash(
        *,
        pending_goal_op: dict[str, Any] | None,
        attach_goal_request: bool,
        channel_id: Any,
        query: Any,
    ) -> bool:
        """Whether to parse chat text ``/goal ...`` (TUI only, when no structured op)."""
        if pending_goal_op is not None or attach_goal_request:
            return False
        if str(channel_id or "").strip().lower() != "tui":
            return False
        return isinstance(query, str)

    @staticmethod
    def _parse_goal_slash_intent(query: str) -> dict[str, Any] | None:
        """Parse ``/goal ...`` into an action dict without touching GoalManager."""
        text = query.strip()
        if not text.startswith("/goal"):
            return None
        args = text[5:].strip()
        if not args:
            return {"action": "get"}
        lower = args.lower()
        if lower in {"pause", "resume", "clear"}:
            return {"action": lower}
        if lower.startswith("set "):
            return {"action": "set", "objective": args[4:].strip()}
        if lower == "set":
            return {"action": "set", "objective": ""}
        return {"action": "set", "objective": args}

    def _is_ack_only_dispatch(self, params: Any) -> bool:
        """Steer / follow_up prefer an existing reader when one is present."""
        mode = self._resolve_input_dispatch_mode(params)
        return mode in (InputDispatchMode.STEER, InputDispatchMode.FOLLOW_UP)

    @staticmethod
    def _is_interrupt_resume_dispatch(params: Any) -> bool:
        """HITL answers must inject into the existing interaction when possible.

        Permission / confirm / ask-user resumes arrive as ``chat.send`` with
        ``answers``.  When a Goal (or other) consumer already holds the output
        lease, ``attach_output`` returns ``None`` — we must still ``send_input``
        so InteractiveInput reaches DeepAgent; otherwise the tool stays blocked
        while Goal keeps running.
        """
        if not isinstance(params, dict):
            return False
        source = str(params.get("source") or "").strip()
        answers = params.get("answers")
        request_id = str(params.get("request_id") or "").strip()
        if (
            bool(request_id)
            and isinstance(answers, list)
            and source in {
                "ask_user_interrupt",
                "confirm_interrupt",
                "permission_interrupt",
                "evolution_interrupt",
            }
        ):
            return True
        from jiuwenswarm.gateway.message_handler.evolution_approval import (
            is_interrupt_evolution_approval_answer_payload,
        )

        return is_interrupt_evolution_approval_answer_payload(params)

    def _should_inject_into_existing_interaction(self, params: Any) -> bool:
        """Whether input must be sent even when this request cannot take the lease."""
        return self._is_ack_only_dispatch(params) or self._is_interrupt_resume_dispatch(
            params
        )

    def _prepare_confirmation_resume(
        self, session_id: str, params: dict[str, Any], inputs: dict[str, Any],
    ) -> bool:
        """Validate the displayed expert choice ID, then restore Core's interrupt ID."""
        from openjiuwen.core.session.interaction.interactive_input import InteractiveInput
        from jiuwenswarm.symphony.expert_confirmation import pending_confirmation
        from jiuwenswarm.symphony.expert_team import CONFIRMATION_NONCE_KEY, PLAN_TOOL_NAME

        session = getattr(self._instance, "_loop_session", None)
        if session is None or session.get_session_id() != session_id:
            return False
        request_id = str(params.get("request_id") or "")
        pending = pending_confirmation(session, request_id)
        if pending is None:
            return False
        if pending[0] != PLAN_TOOL_NAME:
            return True
        _, call_id, metadata = pending
        round_state = self._dynamic_expert_rounds.get(session_id)
        query = inputs.get("query")
        if (round_state is None or not isinstance(query, InteractiveInput)
                or query.raw_inputs is not None or set(query.user_inputs) != {request_id}
                or not isinstance(query.user_inputs[request_id], dict)):
            return False
        nonce = round_state.claim_confirmation_resume(session_id, call_id, metadata)
        if nonce is None:
            return False
        core_input = InteractiveInput()
        core_input.update(call_id, {**query.user_inputs[request_id], CONFIRMATION_NONCE_KEY: nonce})
        inputs["query"] = core_input
        return True

    def _is_fresh_turn_request(self, params: Any) -> bool:
        """Whether this ``chat.send`` opens a brand-new user turn.

        HITL 作答走 ``answers`` + ``source``（见 :meth:`_is_interrupt_resume_dispatch`），
        steer / follow_up 是喂给在跑轮次的插入语，两者都不算新一轮。其余带非空
        query 的消息就是用户新开的一轮，必须先把残留的中断状态清掉，否则会被
        旧中断当成续跑输入吞掉。
        """
        if not isinstance(params, dict):
            return False
        if self._is_ack_only_dispatch(params) or self._is_interrupt_resume_dispatch(params):
            return False
        query = params.get("query")
        return isinstance(query, str) and bool(query.strip())

    async def _close_dynamic_expert_round(
        self, session_id: str, *, expected: Any = None,
    ) -> None:
        """Release task-scoped experts without closing a newer round."""
        round_state = self._dynamic_expert_rounds.get(session_id)
        if round_state is None or (expected is not None and round_state is not expected):
            return
        self._dynamic_expert_rounds.pop(session_id, None)
        await round_state.close()
        if self._instance is not None and session_id not in self._dynamic_expert_rounds:
            self._instance.system_prompt_builder.remove_section("symphony_expert_turn")

    async def _discard_stale_interrupt_for_fresh_turn(self, request: AgentRequest) -> None:
        """Drop a leftover HITL interrupt so a new user turn is never swallowed."""
        try:
            dropped = await self._clear_pending_interaction_interrupt(
                request.session_id,
                require_pure_ask_user=False,
                force=True,
            )
        except Exception:
            logger.warning(
                "[JiuWenSwarmDeepAdapter] fresh turn: failed to drop stale "
                "interaction state session=%s request_id=%s",
                request.session_id,
                request.request_id,
                exc_info=True,
            )
            return
        if dropped:
            logger.warning(
                "[JiuWenSwarmDeepAdapter] fresh turn: dropped stale interaction "
                "state before handling new message session=%s request_id=%s",
                request.session_id,
                request.request_id,
            )

    @staticmethod
    def _structured_goal_op_from_request(
        request: AgentRequest,
    ) -> dict[str, Any] | None:
        """Map streaming ``command.goal`` set/resume onto the attach→control path.

        Plain chat text like ``/goal set ...`` is never parsed here — only an
        explicit ``command.goal`` method (Web/TUI structured API).
        """
        if request.req_method != ReqMethod.COMMAND_GOAL:
            return None
        raw = request.params if isinstance(request.params, dict) else {}
        action = str(raw.get("action", "get") or "get").strip().lower()
        if action not in {"set", "resume"}:
            return None
        op: dict[str, Any] = {"action": action}
        if action == "set":
            objective = raw.get("objective")
            op["objective"] = objective if isinstance(objective, str) else ""
            op["overwrite_confirmed"] = bool(raw.get("overwrite_confirmed", False))
            for key in ("token_budget", "max_attempts"):
                value = raw.get(key)
                if value is None or isinstance(value, bool):
                    continue
                if isinstance(value, int):
                    op[key] = value
                elif isinstance(value, str) and value.strip().lstrip("-").isdigit():
                    op[key] = int(value.strip())
        return op

    async def _abort_shared_agent_if_safe(self, normalized_sid: str, intent: str) -> None:
        """Global DeepAgent/scheduler abort when safe for unrelated sessions."""
        if self._instance is None:
            return
        # Never abort while a goal round is in flight.  The goal supervisor owns
        # its lifecycle; aborting the shared DeepAgent here (e.g. from a
        # stream_cancel triggered by the frontend's cancel-before-send) would
        # kill the goal producer and freeze the backend for the goal session.
        if self._has_active_goal_round():
            logger.info(
                "[JiuWenSwarmDeepAdapter] interrupt(%s): active goal round -> "
                "skip instance.abort (goal controlled via /goal pause|clear): session=%s",
                intent,
                normalized_sid,
            )
            return
        other_count = self._other_active_sessions(normalized_sid)
        if other_count > 0:
            # instance.abort() is a global operation on the shared DeepAgent —
            # it aborts ALL sessions, not just the target.  When other sessions
            # are active, we must NOT call it.  Per-session teardown (rail abort,
            # _cancel_session_agent_tasks, shell process kill) is sufficient to
            # stop the target session's work without collateral damage.
            logger.info(
                "[JiuWenSwarmDeepAdapter] interrupt(%s): 跳过 instance.abort/scheduler cancel，"
                "其他 session 仍活跃 (count=%d, active=%s)",
                intent,
                other_count,
                dict(self._active_session_ids),
            )
            return
        await self._halt_deep_agent_execution(intent)

    async def process_interrupt(self, request: AgentRequest) -> AgentResponse:
        """处理 interrupt 请求.

        根据 intent 分流：
        - pause: 暂停循环（不取消任务）
        - resume: 恢复已暂停的循环
        - cancel: 为当前 session 生成取消结果与清理信息；真正停任务由 SessionManager 完成
        - supplement: 取消当前任务但保留 todo

        Args:
            request: AgentRequest，params 中可包含：
                - intent: 中断意图 ('pause' | 'cancel' | 'resume' | 'supplement')
                - new_input: 新的用户输入（用于切换任务）

        Returns:
            AgentResponse 包含 interrupt_result 事件数据
        """
        if not self._is_session_scoped_adapter:
            if isinstance(request.params, dict):
                intent_for_dispatch = request.params.get("intent", "cancel")
            else:
                intent_for_dispatch = "cancel"
            if intent_for_dispatch in ("cancel", "supplement"):
                # cancel/supplement：若该 session 尚无 session-scoped adapter（即没有 in-flight 流），
                # 则不创建——创建会跑完整 agent 初始化（17 rail + ensure_initialized，
                # 真实场景含 ProjectMemoryRail 扫描，耗时可达数十秒），把 cancel 处理本身卡住，
                # 后续 esc 的 interrupt 全堵在队列里 → AgentServer 响应超时。
                # 拿不到 cached adapter 即"无运行中任务"，直接 fallthrough 到主 adapter 的
                # cancel 逻辑（下方 `not _session_is_active` 分支会跑 per-session teardown 并返回 success）。
                cached = self._get_cached_session_adapter(request.session_id)
                if cached is None:
                    logger.info(
                        "[JiuWenSwarmDeepAdapter] interrupt(%s): no cached session adapter for "
                        "session=%s, skip create (no in-flight stream) — fallthrough to shared teardown",
                        intent_for_dispatch,
                        request.session_id,
                    )
                else:
                    try:
                        return await cached.process_interrupt(request)
                    finally:
                        # 方案A：用户 cancel/supplement 单回合后，agent 实例仍存活、会话仍
                        # 会被复用。刷新主 adapter 的 last_used，避免本会话被随后的
                        # _evict_idle_session_adapters() 当成 idle 而 cleanup()。
                        # cleanup 会 _teardown_agent_owned_tools 清空本会话全部工具，
                        # 而 cancel 后 agent 不重建 → 工具永不恢复 → [120001] not found。
                        if request.session_id:
                            self._touch_session_adapter(request.session_id)
                        await self._evict_idle_session_adapters()
            else:
                # pause/resume：需要 session-scoped adapter 的 StreamEventRail，按原逻辑创建。
                session_adapter = await self._get_or_create_session_adapter(request.session_id)
                try:
                    return await session_adapter.process_interrupt(request)
                finally:
                    await self._evict_idle_session_adapters()

        intent = request.params.get("intent", "cancel")
        new_input = request.params.get("new_input")
        # 在任何取消 await 前固定目标；取消结束时 active_round 可能已是下一轮。
        active = getattr(self._instance, "active_round", None)
        target_request_id = getattr(getattr(active, "work", None), "request_id", None)
        if not isinstance(target_request_id, str):
            target_request_id = None

        # Interaction-managed sessions: route cancel/supplement through
        # DeepAgent.cancel_round instead of the global DeepAgent abort + raw
        # asyncio-task cancellation path.  The global path kills the shared
        # stream producer out-of-band, which leaves the interaction supervisor's
        # session stream consumer hanging forever and stops the
        # backend from responding to any further messages.  The owning output
        # stream closes with abort_active_round=True for stream requests (primary
        # path).  cancel_round below is the idempotent unary fallback: it aborts
        # the current user OR goal attempt but never clears GoalRecord.
        if (
            self._instance is not None
            and self._instance_interaction_started()
            and intent in ("cancel", "supplement")
        ):
            return await self._process_interaction_interrupt(request, intent, new_input, target_request_id)

        # Session guard: only execute interrupt operations if the target session
        # is currently active on this adapter. Without this guard, a shared adapter
        # (cached by mode:sub_mode:project_dir) would abort/pause ALL concurrent
        # sessions when any one session is interrupted.
        # Normalize session_id the same way process_message_*_impl does, so that
        # an empty-string or None request.session_id doesn't bypass the guard.
        _normalized_sid = self._resolve_interrupt_session_id(request.session_id)
        _session_is_active = self._is_session_active(_normalized_sid)
        if not _session_is_active and intent in ("pause", "resume"):
            logger.info(
                "[JiuWenSwarmDeepAdapter] interrupt(%s): session=%s not active on this "
                "adapter, skipping pause/resume (active_sessions=%s)",
                intent,
                request.session_id,
                dict(self._active_session_ids),
            )
        elif not _session_is_active and intent in ("cancel", "supplement"):
            logger.info(
                "[JiuWenSwarmDeepAdapter] interrupt(%s): session=%s not in active counter "
                "(stream may have unwound); still running per-session teardown "
                "(active_sessions=%s)",
                intent,
                request.session_id,
                dict(self._active_session_ids),
            )

        success = True
        cancelled_tool_results = []

        if intent == "pause":
            # 暂停：通过 StreamEventRail 在下一个 model_call/tool_call checkpoint 阻塞
            if _session_is_active and self._stream_event_rail is not None:
                self._stream_event_rail.pause(request.session_id)
                logger.info(
                    "[JiuWenSwarmDeepAdapter] interrupt: 已暂停执行 request_id=%s",
                    request.request_id,
                )
            message = "任务已暂停"

        elif intent == "resume":
            # 恢复：解除 StreamEventRail 的 pause 阻塞 + 清除 abort 标志
            if _session_is_active and self._stream_event_rail is not None:
                self._stream_event_rail.resume(request.session_id)
                logger.info(
                    "[JiuWenSwarmDeepAdapter] interrupt: 已恢复执行 request_id=%s",
                    request.request_id,
                )
            message = "任务已恢复"

        elif intent == "supplement":
            # supplement: 停止当前执行，但保留 todo（新任务会根据 todo 待办继续执行）
            cancelled_tool_results = await self._stop_session_interrupt_work(
                request.session_id,
                intent="supplement",
            )
            if _session_is_active:
                # Global abort is safe only when this session has work in flight.
                # When inactive, another session may have just started — aborting
                # the shared DeepAgent would kill it as collateral damage.
                await self._abort_shared_agent_if_safe(_normalized_sid, "supplement")
            # 不清理 todo — 保留给新任务继续
            logger.info(
                "[JiuWenSwarmDeepAdapter] interrupt(supplement): 已停止执行 request_id=%s",
                request.request_id,
            )
            message = "任务已切换"

        else:
            # cancel（默认）：终止当前正在运行的 agent 任务，未完成的 todo 保持原状态。
            # 必须同时调用 rail.abort() 和 instance.abort()，否则流式模式下
            # DeepAgent 的 _run_task_loop_stream 后台 Task 不会停止
            # （stream_task.cancel() 只取消了 chunk 转发 Task，不影响 _stream_process）。
            # SessionManager.cancel_session_task 仅管理非流式队列 Task，对流式后台 Task 无效。
            cancelled_tool_results = await self._stop_session_interrupt_work(
                request.session_id,
                intent="cancel",
                reset_for_new_task=True,
            )
            if _session_is_active:
                # Global abort is safe only when this session has work in flight.
                # When inactive, another session may have just started — aborting
                # the shared DeepAgent would kill it as collateral damage.
                await self._abort_shared_agent_if_safe(_normalized_sid, "cancel")
            logger.info(
                "[JiuWenSwarmDeepAdapter] interrupt(cancel): 已设置 abort 并解除 pause 阻塞"
            )

            # abort 会把 context_engine 内存回滚到本轮开始前。下一轮 invoke 走
            # Runner.run_agent_streaming(self._instance, inputs) 不传 session，core 会新建
            # 另一个 session 对象 pre_run reload checkpointer，读到的是旧 invoke finally
            # commit 的 stale state (停在步骤3) -> 丢步骤4。这里把 disk 上已 persist 的
            # user + assistant finals 重建 (load_history_records + _build_messages_for_model)，
            # 用 create_context(history) + save_contexts 写进一个预置 session 的 state，
            # _pre_run_done=True 防止 _prepare_agent 再 reload 覆盖。process_message_stream_impl
            # 取出传 run_agent_streaming(session=预置session)，core 复用该 session，create_context
            # load 预置的 52 而非 stale 18。代价是 tool_call/tool_result 语义被扁平化。
            await self._prepare_rewind_session_for_next_invoke(
                request.session_id, reason="interrupt(cancel)",
            )

            # 停止时不改 todo 状态：未完成项保持原状态，不标为 cancelled
            if request.session_id:
                # Cancel auto_harness active run if exists
                try:
                    if self._auto_harness_service is not None \
                        and self._auto_harness_service.has_active_run(request.session_id):
                        self._auto_harness_service.cancel_session_run(request.session_id)
                        logger.info(
                            "[JiuWenSwarmDeepAdapter] interrupt(cancel): cancelled auto_harness run for session=%s",
                            request.session_id,
                        )
                except Exception as exc:
                    logger.warning(
                        "[JiuWenSwarmDeepAdapter] Failed to cancel auto_harness run: %s",
                        exc,
                    )

            logger.info(
                "[JiuWenSwarmDeepAdapter] interrupt(cancel): 已停止执行 request_id=%s",
                request.request_id,
            )
            if new_input:
                message = "已切换到新任务"
            else:
                message = "任务已取消"

        payload = {
            "event_type": "chat.interrupt_result",
            "intent": intent,
            "success": success,
            "message": message,
        }

        if new_input:
            payload["new_input"] = new_input

        # cancel 后附带被中断的工具执行结果，通知前端更新状态
        if cancelled_tool_results:
            payload["cancelled_tools"] = cancelled_tool_results
            # 写入历史记录，确保刷新网页后工具状态正确显示
            await self._append_cancelled_tools_to_history(request, cancelled_tool_results, target_request_id)

        # 方案A：用户 cancel/supplement 单回合后，agent 实例仍存活、会话仍
        # 会被复用。刷新主 adapter 的 last_used，避免本会话被随后的
        # _evict_idle_session_adapters() 当成 idle 而 cleanup()。
        # cleanup 会 _teardown_agent_owned_tools 清空本会话全部工具，
        # 而 cancel 后 agent 不重建 → 工具永不恢复 → [120001] not found。
        if request.session_id and intent in ("cancel", "supplement"):
            self._touch_session_adapter(request.session_id)

        if intent in ("cancel", "supplement"):
            await self._close_dynamic_expert_round(
                self._resolve_interrupt_session_id(request.session_id)
            )

        return AgentResponse(
            request_id=request.request_id,
            channel_id=request.channel_id,
            ok=True,
            payload=payload,
            metadata=request.metadata,
        )

    async def _process_interaction_interrupt(
        self,
        request: "AgentRequest",
        intent: str,
        new_input: Any,
        target_request_id: str | None = None,
    ) -> "AgentResponse":
        """Handle cancel/supplement for an interaction-managed session.

        Closing the owning interaction output stream is the primary shutdown
        path for streaming hosts.  This unary handler is the idempotent
        fallback: ``cancel_round`` aborts the current user or goal attempt
        without clearing GoalRecord.  For user cancel, pause an ACTIVE goal
        first so the GoalBar stops continuing after the round is aborted.
        """
        if target_request_id is None:
            active = getattr(self._instance, "active_round", None)
            rid = getattr(getattr(active, "work", None), "request_id", None)
            target_request_id = rid if isinstance(rid, str) else None
        guard_manager = getattr(self._instance, "dll_guard_manager", None)
        guard_request_id = target_request_id
        if request.req_method == ReqMethod.CHAT_CANCEL and isinstance(request.params, dict):
            explicit_request_id = request.params.get("request_id")
            if isinstance(explicit_request_id, str) and explicit_request_id:
                guard_request_id = explicit_request_id
        guard_resume_request_ids = getattr(request, "_guard_resume_request_ids", ())
        guard_targets = ()
        if guard_manager is not None:
            if guard_manager.session_id == self._resolve_interrupt_session_id(request.session_id):
                guard_targets = guard_manager.interrupt_targets(
                    guard_request_id, resume_request_ids=guard_resume_request_ids,
                )
            else:
                guard_manager = None
        paused_goal_payload: dict[str, Any] | None = None
        if intent == "cancel":
            try:
                goal_manager = self._get_goal_manager()
                if goal_manager is not None:
                    record = await goal_manager.get()
                    status = getattr(record, "status", None) if record is not None else None
                    if status is GoalStatus.ACTIVE:
                        paused = await goal_manager.pause()
                        paused_goal_payload = self._goal_record_payload(paused)
                        logger.info(
                            "[JiuWenSwarmDeepAdapter] interrupt(cancel): paused ACTIVE goal "
                            "session=%s",
                            request.session_id,
                        )
            except Exception:
                logger.exception(
                    "[JiuWenSwarmDeepAdapter] interrupt(cancel): goal pause failed "
                    "session=%s",
                    request.session_id,
                )

        cancelled = False
        # Collect in-flight tools without cancelling the stream producer task —
        # interaction cancel must keep round ownership in cancel_round().
        cancelled_tool_results = self._collect_cancelled_tools_for_session(
            request.session_id,
            reset_for_new_task=(intent == "cancel"),
        )
        try:
            cancelled = await self._instance.cancel_round(
                reason="user_cancel",
            )
            logger.info(
                "[JiuWenSwarmDeepAdapter] interrupt(%s): interaction round cancel "
                "cancelled=%s session=%s",
                intent,
                cancelled,
                request.session_id,
            )
        except Exception:
            logger.exception(
                "[JiuWenSwarmDeepAdapter] interrupt(%s): interaction cancel failed",
                intent,
            )
        if guard_manager is not None and guard_request_id is not None:
            guard_targets = {*guard_targets, *guard_manager.interrupt_targets(
                guard_request_id, resume_request_ids=guard_resume_request_ids,
            )}
        if guard_targets:
            try:
                await guard_manager.interrupt(guard_targets)
            except Exception:
                # 保留 toc-stable 的中断回执语义；所属进程清理失败只记录，不影响其他轮次。
                logger.exception(
                    "DLL Guard interrupt failed: session=%s request=%s",
                    request.session_id, guard_request_id,
                )
        if cancelled and intent == "cancel":
            # 被停止的轮次没有任何产出，会在会话历史里留下无回复的用户消息
            # （悬空消息）；登记计数，下一次普通 chat.send 派发时消费并注入
            # 提示（_consume_stopped_rounds_reminder），避免模型把已停止的
            # 请求当作待处理任务回应。supplement 是换输入续跑，不算放弃。
            self._stopped_unanswered_rounds = (
                getattr(self, "_stopped_unanswered_rounds", 0) + 1
            )
        # cancel 会放弃整个当前交互回合；supplement 仅在纯 ask_user 回合下做
        # 保守清理。两者都必须同时移除持久化 interrupt state 和上下文尾部
        # tool_call，否则下一条普通消息会被旧交互当作回答消费。
        if intent == "cancel":
            await self._clear_pending_interaction_interrupt(
                request.session_id,
                require_pure_ask_user=False,
            )
            if not cancelled:
                _cancel_sid = self._resolve_interrupt_session_id(
                    request.session_id
                )
                if self._is_deep_agent_executing_for_session(_cancel_sid):
                    await self._abort_shared_agent_if_safe(_cancel_sid, "cancel")
        elif isinstance(new_input, str) and new_input.strip():
            await self._clear_pending_interaction_interrupt(request.session_id)
        if intent in ("cancel", "supplement"):
            await self._close_dynamic_expert_round(
                self._resolve_interrupt_session_id(request.session_id)
            )
        message = "任务已切换" if intent == "supplement" else "任务已取消"

        payload: dict[str, Any] = {
            "event_type": "chat.interrupt_result",
            "intent": intent,
            "success": True,
            "message": message,
        }
        if new_input:
            payload["new_input"] = new_input
        if paused_goal_payload is not None:
            # Always return the paused snapshot on the interrupt response so
            # Web/TUI can refresh GoalBar even when no output lease remains
            # to receive goal.updated.
            payload["goal"] = paused_goal_payload
        if cancelled_tool_results:
            payload["cancelled_tools"] = cancelled_tool_results
            await self._append_cancelled_tools_to_history(request, cancelled_tool_results, target_request_id)

        # 方案A：用户 cancel/supplement 单回合后，agent 实例仍存活、会话仍
        # 会被复用。刷新主 adapter 的 last_used，避免本会话被随后的
        # _evict_idle_session_adapters() 当成 idle 而 cleanup()。
        # cleanup 会 _teardown_agent_owned_tools 清空本会话全部工具，
        # 而 cancel 后 agent 不重建 → 工具永不恢复 → [120001] not found。
        if request.session_id and intent in ("cancel", "supplement"):
            self._touch_session_adapter(request.session_id)

        return AgentResponse(
            request_id=request.request_id,
            channel_id=request.channel_id,
            ok=True,
            payload=payload,
            metadata=request.metadata,
        )

    async def _close_interaction_stream(
        self, stream: InteractionOutputStream, *, abort_active_round: bool, session_id: str, request_id: str,
    ) -> None:
        """Close an output lease and stop only the matching guarded jobs."""
        guard_manager = getattr(self._instance, "dll_guard_manager", None)
        try:
            await stream.close(abort_active_round=abort_active_round)
        finally:
            if abort_active_round and request_id and guard_manager is not None and guard_manager.session_id == session_id:
                targets = guard_manager.interrupt_targets(request_id)
                if targets:
                    await guard_manager.interrupt(targets)

    async def _reclaim_output_stream_for_new_round(
        self,
        request: "AgentRequest",
        session_id: str,
        *,
        timeout_seconds: float = 5.0,
        poll_interval_seconds: float = 0.1,
        settle_seconds: float = 10.0,
    ) -> Optional["InteractionOutputStream"]:
        """普通对话取输出租约；被旧轮悬挂占用时重放 interrupt 收回。

        ``attach_output`` 在租约被其他消费者持有时返回 None。网关的
        cancel-then-start 顶替通常保证派发新消息前旧流已结束，但「取消早于
        旧轮注册」的竞态（手机发送后立即终止，cancel 与消息在途中交错）会
        让 fire-and-forget 中断扑空，旧轮带着租约跑到自然结束——期间同
        session 的后续 chat.send 全部静默退化为只回 runtime.accepted
        （前端「本轮无响应」）。这里重放一次 interrupt(cancel)（与网关中断
        同一条清理路径：暂停 ACTIVE goal、cancel_round、清 pending
        interrupt state），并在时限内轮询等待旧消费者释放租约。

        Args:
            request: 触发本次取回的 chat.send 请求，interrupt 复用其
                session/request 标识做清理。
            session_id: 会话 id。
            timeout_seconds: 等待租约释放的总时限（秒）。
            poll_interval_seconds: 租约轮询间隔（秒）。

        Returns:
            拿到租约时返回输出流；超时仍被占用返回 None，由调用方显式
            报错收尾。

        Raises:
            RuntimeError: 交互已终止时由 ``attach_output`` 原样上抛。
        """
        stream = await self._instance.attach_output()
        if stream is not None:
            return stream
        logger.warning(
            "[JiuWenSwarmDeepAdapter] 新消息输出租约被旧消费者占用，"
            "重放 interrupt 收回: session=%s request_id=%s",
            session_id,
            request.request_id,
        )
        await self._process_interaction_interrupt(request, "cancel", None)
        # ── 顶替栅栏（fence）：等待被取消的旧轮回调完全退出后再放行 ──
        # cancel_round 内部对旧 exec task 的取消是"有界等待(1.5s) + 后台收尾"：
        # 返回 cancelled=True 时旧轮的 LLM I/O 可能仍在排空。若此刻立即 attach
        # 并派发新消息：(a) 旧轮残余产出会流入新租约（内容串味）；(b) 新回合的
        # dispatch 可能被旧轮未完成的收尾阻塞（实测 120s 僵尸、仅 keepalive，
        # 见 docs/bug_busy_default_lease_reclaim_cancel_race.md）。这里轮询等待
        # 旧轮回调彻底退出（_active_interaction_round 清空）后再放行；超时则
        # 返回 None 走 OUTPUT_LEASE_BUSY 显式报错路径（宁可显式失败，不僵尸）。
        settle_deadline = time.monotonic() + settle_seconds
        while True:
            active_round = getattr(self._instance, "active_round", None)
            if active_round is None:
                break
            if time.monotonic() >= settle_deadline:
                logger.warning(
                    "[JiuWenSwarmDeepAdapter] 顶替后旧轮回调未完全退出，放弃接管: "
                    "session=%s request_id=%s settle_timeout_s=%.1f",
                    session_id,
                    request.request_id,
                    settle_seconds,
                )
                return None
            await asyncio.sleep(0.2)
        started_at = time.monotonic()
        deadline = started_at + timeout_seconds
        while True:
            stream = await self._instance.attach_output()
            if stream is not None:
                logger.info(
                    "[JiuWenSwarmDeepAdapter] 输出租约已收回: session=%s "
                    "request_id=%s waited_ms=%.0f",
                    session_id,
                    request.request_id,
                    (time.monotonic() - started_at) * 1000,
                )
                return stream
            if time.monotonic() >= deadline:
                logger.warning(
                    "[JiuWenSwarmDeepAdapter] 输出租约收回超时: session=%s "
                    "request_id=%s timeout_s=%.1f",
                    session_id,
                    request.request_id,
                    timeout_seconds,
                )
                return None
            await asyncio.sleep(poll_interval_seconds)

    def _consume_stopped_rounds_reminder(self) -> str | None:
        """消费「被用户停止且未回复」的轮次计数，生成一次性模型提示。

        interrupt(cancel) 命中的轮次被中止时没有任何产出，会在会话历史里
        留下一条无回复的用户消息（悬空消息）。下一条普通消息的模型会把这些
        悬空消息当作待处理请求回应——实测：手机停止「生成图片」后发送
        「你好」，模型回复的却是图片生成的引导话术。这里在普通 chat.send
        派发时消费计数，返回一段 ``<system-reminder>``（模型系统提示中已
        声明该标签承载系统信息），提醒模型不要主动回应这些请求；最新消息
        要求接着做时，先查看任务清单再继续。

        Returns:
            存在被停止未回复轮次时返回提醒文本（计数已清零）；否则 None。
        """
        stopped = getattr(self, "_stopped_unanswered_rounds", 0)
        if stopped <= 0:
            return None
        self._stopped_unanswered_rounds = 0
        logger.info(
            "[JiuWenSwarmDeepAdapter] 注入被停止请求提示: session=%s "
            "stopped_rounds=%d",
            getattr(self, "_parent_session_id", None),
            stopped,
        )
        # 「继续」类消息本身就是要接着做被停止的任务，提示不能一刀切禁止；
        # 停止时同一批里已写入的 todo 更新可能没进上下文，接着做之前先读一次清单。
        return (
            "<system-reminder>用户此前主动停止了 "
            f"{stopped} 条未获得回复的请求（对应会话中未被应答的用户消息）。"
            "不要主动回应这些请求，以最新一条用户消息为准；"
            "如果最新消息要求接着做之前的任务，先用 todo_list 查看当前任务清单（有清单时），"
            "再在原有条目上继续推进。</system-reminder>"
        )

    def _cancel_scheduler_running_tasks(self) -> None:
        """Cancel in-flight asyncio.Tasks in the Controller's TaskScheduler.

        Cooperative abort (rail.abort + instance.abort) only stops at checkpoints,
        but in-flight LLM HTTP requests need CancelledError injected directly
        at the await point to abort immediately.
        """
        try:
            controller = getattr(self._instance, '_loop_controller', None)
            if controller is None:
                return
            scheduler = getattr(controller, '_task_scheduler', None)
            if scheduler is None:
                return
            running = getattr(scheduler, '_running_tasks', None)
            if not running:
                return
            cancelled_count = 0
            for _task_id, (_executor, exec_task) in list(running.items()):
                if exec_task is not None and not exec_task.done():
                    exec_task.cancel()
                    cancelled_count += 1
            if cancelled_count > 0:
                logger.info(
                    "[JiuWenSwarmDeepAdapter] interrupt: 已取消 %d 个 TaskScheduler 运行中的任务",
                    cancelled_count,
                )
        except Exception as exc:
            logger.warning(
                "[JiuWenSwarmDeepAdapter] _cancel_scheduler_running_tasks 失败: %s",
                exc,
            )

    async def abort_on_gateway_disconnect(self) -> None:
        """Gateway 与 AgentServer 的 WebSocket 断开时：与 interrupt(cancel) 同样中止 rail 与 DeepAgent 实例。

        Note: 这是基础设施级别的事件，会无条件 abort 共享 adapter 上的所有 session。
        与 process_interrupt 的 session guard 不同，gateway 断开意味着前端已无法接收响应，
        继续运行没有意义，因此不需要 other_sessions 保护。
        """
        if not self._is_session_scoped_adapter:
            for adapter in list(self._session_adapters.values()):
                await adapter.abort_on_gateway_disconnect()

        if self._stream_event_rail is not None:
            # Abort all active sessions on this shared adapter.
            # Use list() snapshot since abort() doesn't mutate the Counter.
            active = [sid for sid, count in self._active_session_ids.items() if count > 0]
            if active:
                for sid in active:
                    self._stream_event_rail.abort(sid)
            else:
                # Fallback: no active sessions tracked, abort default
                self._stream_event_rail.abort()
        # Cancel scheduler tasks FIRST to break the circular wait:
        #   instance.abort() awaits _stream_process_task, which may be stuck
        #   in an LLM HTTP request that won't be cancelled until
        #   _cancel_scheduler_running_tasks() runs.
        self._cancel_scheduler_running_tasks()
        if self._instance is not None:
            try:
                await self._instance.abort()
            except Exception as exc:
                logger.warning(
                    "[JiuWenSwarmDeepAdapter] abort_on_gateway_disconnect instance.abort failed: %s",
                    exc,
                )
        for session_id in list(self._dynamic_expert_rounds):
            await self._close_dynamic_expert_round(session_id)
        # Safety net: cancel again in case new scheduler tasks were spawned
        # between the first cancel and abort().
        self._cancel_scheduler_running_tasks()

    @staticmethod
    def _model_looks_usable(model: Model | None) -> bool:
        if model is None:
            return False
        mcc_obj = getattr(model, "model_client_config", None)
        if not isinstance(mcc_obj, ModelClientConfig):
            return False
        return _mcc_looks_usable({
            "api_key": mcc_obj.api_key,
            "api_base": getattr(mcc_obj, "api_base", None),
            "client_provider": getattr(mcc_obj, "client_provider", None),
        })

    def _has_valid_model_config(self, requested_model_name: str = "") -> bool:
        """检查本次请求实际会使用的模型配置是否有效。"""
        return self._model_looks_usable(
            self._resolve_model_by_name(requested_model_name)
        )

    async def handle_user_answer(self, request: AgentRequest) -> AgentResponse:
        """Handle chat.user_answer request."""
        if not self._is_session_scoped_adapter:
            session_adapter = await self._get_or_create_session_adapter(request.session_id)
            try:
                return await session_adapter.handle_user_answer(request)
            finally:
                await self._evict_idle_session_adapters()

        request_id = (
            request.params.get("request_id", "") if isinstance(request.params, dict) else ""
        )
        answers = request.params.get("answers", []) if isinstance(request.params, dict) else []
        session_id = request.session_id
        resolved = False
        if request_id.startswith("team_skill_evolve_"):
            resolved = await self.handle_team_skill_evolve_approval(
                request_id,
                answers,
                session_id,
                request.channel_id,
            )
        elif request_id.startswith("evolve_simplify_"):
            resolved = await self._handle_simplify_approval(
                request_id,
                answers,
                session_id,
                request.channel_id,
                evolution_meta_from_params(request.params),
            )
        elif request_id.startswith("skill_evolve_"):
            resolved = await self._handle_evolution_approval(request_id, answers)
        elif self._is_interrupt_skill_evolution_approval_params(request_id, request.params):
            logger.warning(
                "[JiuWenSwarmDeepAdapter] interrupt evolution approval received via "
                "chat.user_answer; gateway should route it as chat.send: request_id=%s",
                request_id,
            )
        elif self._is_regular_skill_evolution_approval_params(request.params):
            resolved = await self._handle_evolution_approval(request_id, answers)

        return AgentResponse(
            request_id=request.request_id,
            channel_id=request.channel_id,
            ok=True,
            payload={"accepted": True, "resolved": resolved},
            metadata=request.metadata,
        )

    async def handle_swarmflow_reply(self, request: AgentRequest) -> AgentResponse:
        """Handle chat.swarmflow_reply — deliver a person's reply to a human turn.

        Builds a HumanAgentMessage addressed to ``swarmflow:<run_id>:<corr>``
        (run-scoped; falls back to ``swarmflow:<corr>`` when no run_id) and
        delivers it via ``TeamManager.interact`` — the agent-core thin route
        resolves the pending human-session future on the run's reply topic.
        """
        if not self._is_session_scoped_adapter:
            session_adapter = await self._get_or_create_session_adapter(request.session_id)
            try:
                return await session_adapter.handle_swarmflow_reply(request)
            finally:
                await self._evict_idle_session_adapters()

        params = request.params if isinstance(request.params, dict) else {}
        session_id = params.get("session_id") or request.session_id or ""
        run_id = params.get("run_id")
        corr = params.get("correlation_id") or ""
        answer = params.get("answer") or ""
        logger.info(
            "[WF_DBG] chat.swarmflow_reply req channel_id=%s session_id=%s request_id=%s "
            "run_id=%s correlation_id=%s answer_len=%d",
            request.channel_id,
            session_id,
            request.request_id,
            run_id,
            corr,
            len(answer) if isinstance(answer, str) else 0,
        )
        if not session_id or not corr or answer == "":
            logger.warning(
                "[WF_DBG] chat.swarmflow_reply res ok=False session_id=%s correlation_id=%s error=missing_params",
                session_id,
                corr,
            )
            return AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=False,
                payload={"ok": False, "error": "missing session_id/correlation_id/answer"},
                metadata=request.metadata,
            )

        from jiuwenswarm.agents.harness.team import get_team_manager
        from jiuwenswarm.server.runtime.agent_adapter.team_helpers import (
            build_team_request_metadata,
        )
        from openjiuwen.agent_teams.constants import USER_PSEUDO_MEMBER_NAME
        from openjiuwen.agent_teams.interaction.payload import HumanAgentMessage

        from openjiuwen.agent_teams.schema.events import format_swarmflow_human_reply_target

        target = format_swarmflow_human_reply_target(corr, run_id)
        msg = HumanAgentMessage(
            sender=USER_PSEUDO_MEMBER_NAME,
            target=target,
            body=answer,
        )
        try:
            team_manager = get_team_manager(request.channel_id)
            ok, reason = await team_manager.interact(
                session_id,
                msg,
                request_metadata=build_team_request_metadata(request),
            )
        except Exception as exc:
            logger.warning(
                "[JiuWenSwarmDeepAdapter] swarmflow reply delivery failed: "
                "session_id=%s corr=%s error=%s",
                session_id, corr, exc,
            )
            ok, reason = False, "exception"

        logger.log(
            logging.WARNING if not ok else logging.INFO,
            "[WF_DBG] chat.swarmflow_reply res ok=%s session_id=%s correlation_id=%s error=%s",
            ok,
            session_id,
            corr,
            None if ok else (reason or "failed"),
        )
        return AgentResponse(
            request_id=request.request_id,
            channel_id=request.channel_id,
            ok=bool(ok),
            payload={"ok": True} if ok else {"ok": False, "error": reason or "failed"},
            metadata=request.metadata,
        )

    @staticmethod
    def _is_interrupt_skill_evolution_approval_params(request_id: str, params: Any) -> bool:
        if not isinstance(params, dict):
            return False
        if isinstance(request_id, str) and request_id.startswith("call_"):
            return JiuWenSwarmDeepAdapter._is_regular_skill_evolution_approval_params(params)
        evolution_meta = evolution_meta_from_params(params)
        return (
            evolution_meta.get("approval_transport") == "interrupt"
            and JiuWenSwarmDeepAdapter._is_regular_skill_evolution_approval_params(params)
        )

    @staticmethod
    def _is_regular_skill_evolution_approval_params(params: Any) -> bool:
        if not isinstance(params, dict):
            return False
        if params.get("source") == "skill_evolution_approval":
            return True
        if params.get("approval_schema") == SKILL_EVOLUTION_APPROVAL_SCHEMA:
            return True
        approval_detail = params.get("approval_detail")
        if (
            isinstance(approval_detail, dict)
            and approval_detail.get("schema") == SKILL_EVOLUTION_APPROVAL_SCHEMA
        ):
            return True
        evolution_meta = evolution_meta_from_params(params)
        if evolution_meta.get("event_kind") != "approval":
            return False
        approval_kind = evolution_meta.get("approval_kind")
        rail_kind = evolution_meta.get("rail_kind")
        return approval_kind in (None, "", "evolve") and rail_kind in (None, "", "regular")

    async def handle_heartbeat(self, request: AgentRequest) -> AgentResponse | None:
        """Handle heartbeat request. Returns None to continue normal flow.

        Injects a heartbeat prompt into the query to ensure the LLM receives
        a non-empty user message. Reading HEARTBEAT.md and injecting its content
        into the system prompt is handled by HeartbeatRail in before_model_call.
        """
        sid = str(request.session_id or "")
        if not sid.startswith("heartbeat"):
            return None
        if not self._is_session_scoped_adapter:
            session_adapter = await self._get_or_create_session_adapter(request.session_id)
            try:
                return await session_adapter.handle_heartbeat(request)
            finally:
                await self._evict_idle_session_adapters()

        content = ""
        try:
            deep_config = getattr(self._instance, "deep_config", None) if self._instance else None
            workspace = getattr(deep_config, "workspace", None)
            sys_operation = getattr(deep_config, "sys_operation", None) or self._sys_operation
            if workspace is not None and sys_operation is not None:
                heartbeat_path = str(workspace.get_node_path(WorkspaceNode.HEARTBEAT_MD))
                read_res = await sys_operation.fs().read_file(heartbeat_path, mode="text")
                if read_res.code == 0:
                    content = _clean_heartbeat_content(read_res.data.content)
                else:
                    logger.warning("[JiuWenSwarmDeepAdapter] heartbeat failed to read HEARTBEAT.md")
            else:
                logger.warning("[JiuWenSwarmDeepAdapter] heartbeat workspace/sys_operation not available")
        except Exception as exc:
            logger.warning("[JiuWenSwarmDeepAdapter] heartbeat failed to prepare HEARTBEAT.md content: %s", exc)

        request.params["query"] = (
            "这是一次心跳请求任务，请根据 <heartbeat_user_task> 标签中的内容进行回复。\n"
            "<heartbeat_user_task>\n"
            f"{content}\n"
            "</heartbeat_user_task>"
        )
        logger.info(
            "[JiuWenSwarmDeepAdapter] heartbeat query injected:" " request_id=%s session_id=%s",
            request.request_id,
            request.session_id,
        )
        return None

    async def _handle_evolution_approval(self, request_id: str, answers: list) -> bool:
        """Handle evolution approval via SkillEvolutionRail.on_approve/on_reject.

        Uses the optimizer path: calls rail.on_approve() for accepted records
        which will flush to store and solidify, or rail.on_reject() to discard.
        """
        rail = self._skill_evolution_rail
        if rail is None:
            logger.warning("[JiuWenSwarmDeepAdapter] evolution approval failed: no SkillEvolutionRail")
            return False

        record_ids_by_index = record_ids_from_pending_approval(rail, request_id)
        accepted, approved_record_ids = approved_record_ids_from_answers(
            answers,
            EVOLUTION_ACCEPT_LABELS,
            record_ids_by_index,
        )

        if accepted:
            await approve_evolution_records(
                rail,
                request_id,
                approved_record_ids,
                legacy_fallback=True,
            )
            logger.info("[JiuWenSwarmDeepAdapter] evolution approval accepted: request_id=%s", request_id)
        else:
            await reject_evolution_records(
                rail,
                request_id,
                legacy_fallback=True,
            )
            logger.info("[JiuWenSwarmDeepAdapter] evolution approval rejected: request_id=%s", request_id)

        return True

    # ------------------------------------------------------------------
    # Team Skill approval handlers
    # ------------------------------------------------------------------

    @staticmethod
    def find_team_skill_rail(request_id: str, channel_id: str | None = None):
        """Find TeamSkillEvolutionRail that owns the given pending request_id."""
        try:
            from jiuwenswarm.agents.harness.team import (
                find_team_skill_rail_across_managers,
                get_team_manager,
            )
            rail = get_team_manager(channel_id).find_team_skill_rail_for_request(request_id)
            if rail is not None:
                return rail
            return find_team_skill_rail_across_managers(request_id)
        except Exception:
            return None

    async def handle_team_skill_evolve_approval(
        self,
        request_id: str,
        answers: list,
        session_id: str | None = None,
        channel_id: str | None = None,
    ) -> bool:
        rail = self.find_team_skill_rail(request_id, channel_id)
        if rail is None:
            logger.warning("[JiuWenSwarmDeepAdapter] team skill evolve approval failed: no TeamSkillEvolutionRail")
            return False

        record_ids_by_index = record_ids_from_pending_approval(rail, request_id)
        accepted, approved_record_ids = approved_record_ids_from_answers(
            answers,
            EVOLUTION_ACCEPT_LABELS,
            record_ids_by_index,
        )

        logger.info(
            "[JiuWenSwarmDeepAdapter] team skill evolve approval: request_id=%s, answers=%s, accepted=%s",
            request_id, answers, accepted,
        )

        if accepted:
            await approve_evolution_records(rail, request_id, approved_record_ids)
            # Sync updated team skill from workspace to global team_skills dir.
            try:
                from jiuwenswarm.agents.harness.team import refresh_team_shared_skill_links_across_managers

                refresh_team_shared_skill_links_across_managers(session_id)
            except Exception as exc:
                logger.warning("[JiuWenSwarmDeepAdapter] team shared skill link refresh after approval failed: %s", exc)
            logger.info("[JiuWenSwarmDeepAdapter] team skill evolve accepted: request_id=%s", request_id)
        else:
            await reject_evolution_records(rail, request_id)
            logger.info("[JiuWenSwarmDeepAdapter] team skill evolve rejected: request_id=%s", request_id)

        await self._push_team_skill_evolve_resolution_status(
            request_id,
            session_id=session_id,
            channel_id=channel_id,
            accepted=accepted,
        )
        return True

    async def _handle_team_simplify_approval(
        self,
        request_id: str,
        answers: list,
        session_id: str | None = None,
        channel_id: str | None = None,
    ) -> bool:
        rail = self.find_team_skill_rail(request_id, channel_id)
        if rail is None:
            logger.warning("[JiuWenSwarmDeepAdapter] team simplify approval failed: no TeamSkillEvolutionRail")
            return False

        accepted = answers_select_option(answers, EVOLUTION_EXECUTE_LABELS)
        if accepted:
            await rail.on_approve_simplify(request_id)
            try:
                from jiuwenswarm.agents.harness.team import refresh_team_shared_skill_links_across_managers

                if session_id:
                    refresh_team_shared_skill_links_across_managers(session_id)
            except Exception as exc:
                logger.warning("[JiuWenSwarmDeepAdapter] team shared skill link refresh after simplify failed: %s", exc)
            logger.info("[JiuWenSwarmDeepAdapter] team simplify accepted: request_id=%s", request_id)
        else:
            await rail.on_reject_simplify(request_id)
            logger.info("[JiuWenSwarmDeepAdapter] team simplify rejected: request_id=%s", request_id)

        return True

    async def _handle_simplify_approval(
        self,
        request_id: str,
        answers: list,
        session_id: str | None,
        channel_id: str | None,
        evolution_meta: dict[str, Any],
    ) -> bool:
        rail_kind = str(evolution_meta.get("rail_kind") or "").strip().lower()
        if rail_kind == "team":
            return await self._handle_team_simplify_approval(
                request_id,
                answers,
                session_id,
                channel_id,
            )
        if rail_kind == "regular":
            return await self._handle_governance_approval(request_id, answers, "simplify")

        if self.find_team_skill_rail(request_id, channel_id) is not None:
            return await self._handle_team_simplify_approval(
                request_id,
                answers,
                session_id,
                channel_id,
            )
        return await self._handle_governance_approval(request_id, answers, "simplify")

    @staticmethod
    async def _push_team_skill_evolve_resolution_status(
        request_id: str,
        *,
        session_id: str | None,
        channel_id: str | None,
        accepted: bool,
    ) -> None:
        """Close the frontend evolution status after a team skill approval is resolved."""
        if not session_id:
            return
        from jiuwenswarm.server.gateway_push import WebSocketGatewayPushTransport

        stage = "completed" if accepted else "hidden"
        message = (
            "Team skill evolution accepted"
            if accepted
            else "Team skill evolution rejected"
        )
        try:
            await push_evolution_status(
                EvolutionPushContext(
                    transport=WebSocketGatewayPushTransport(),
                    channel_id=channel_id,
                    session_id=session_id,
                ),
                build_evolution_status_update(
                    request_id=request_id,
                    status="end",
                    stage=stage,
                    message=message,
                ),
                build_server_push_message,
            )
        except Exception as exc:
            logger.warning(
                "[JiuWenSwarmDeepAdapter] team skill evolve status push failed: request_id=%s error=%s",
                request_id,
                exc,
            )

    @staticmethod
    def _approval_chunk_from_event(event: Any) -> dict[str, Any] | None:
        parsed = JiuWenSwarmDeepAdapter._parse_stream_chunk(event)
        if not isinstance(parsed, dict) or parsed.get("event_type") != "chat.ask_user_question":
            return None
        request_id = parsed.get("request_id")
        questions = parsed.get("questions")
        if not isinstance(request_id, str) or not request_id.strip():
            return None
        if not isinstance(questions, list) or not questions:
            return None
        return parsed

    @staticmethod
    def _format_approval_summary(
        *,
        skill_name: str,
        questions: list[Any],
        action_label: str,
    ) -> str:
        summaries = "\n".join(
            f"  {i + 1}. {q.get('question', '')[:200]}" for i, q in enumerate(questions) if isinstance(q, dict)
        )
        return f"已为 Skill '{skill_name}' {action_label} {len(questions)} 条待审批内容：\n{summaries}"

    def _approval_response_from_event_or_records(
        self,
        *,
        skill_name: str,
        event: Any,
        records: list[Any],
        action_label: str,
        no_changes_output: str,
        invalid_output: str,
    ) -> dict[str, Any]:
        parsed = self._approval_chunk_from_event(event)
        if parsed is not None:
            questions = parsed.get("questions", [])
            return {
                "output": self._format_approval_summary(
                    skill_name=skill_name,
                    questions=questions,
                    action_label=action_label,
                ),
                "result_type": "answer",
                "approval_chunks": [parsed],
            }
        if not records:
            return {"output": no_changes_output, "result_type": "answer"}
        return {"output": invalid_output, "result_type": "error"}

    def _approval_response_from_simplify_result(
        self,
        *,
        skill_name: str,
        simplify_result: Any,
    ) -> dict[str, Any]:
        return self._approval_response_from_event_or_records(
            skill_name=skill_name,
            event=getattr(simplify_result, "approval_event", None),
            records=list(getattr(simplify_result, "actions", []) or []),
            action_label="生成",
            no_changes_output=f"Skill '{skill_name}' 经验库状态良好，无需整理。",
            invalid_output=f"Skill '{skill_name}' 精简方案已生成，但审批事件为空或格式无效。",
        )

    def _approval_response_from_evolve_result(
        self,
        *,
        skill_name: str,
        evolve_result: Any,
    ) -> dict[str, Any]:
        return self._approval_response_from_event_or_records(
            skill_name=skill_name,
            event=getattr(evolve_result, "approval_event", None),
            records=list(getattr(evolve_result, "records", []) or []),
            action_label="生成",
            no_changes_output="当前对话未发现明确的演进信号（无工具执行失败、无用户纠正）。\n",
            invalid_output=f"已为 Skill '{skill_name}' 生成演进经验，但审批事件为空或格式无效。",
        )

    async def _handle_governance_approval(
        self, request_id: str, answers: list, kind: str
    ) -> bool:
        """Unified handler for simplify governance approvals."""
        rail = self._skill_evolution_rail
        if rail is None:
            logger.warning("[JiuWenSwarmDeepAdapter] governance approval failed: no SkillEvolutionRail")
            return False

        accept_labels = {"执行"} if kind == "simplify" else set()
        accepted = any(
            isinstance(ans, dict)
            and bool(accept_labels & set(ans.get("selected_options", [])))
            for ans in answers
        )

        if kind == "simplify":
            if accepted:
                await rail.on_approve_simplify(request_id)
            else:
                await rail.on_reject_simplify(request_id)

        logger.info(
            "[JiuWenSwarmDeepAdapter] governance %s %s: request_id=%s",
            kind, "accepted" if accepted else "rejected", request_id,
        )
        return True

    @staticmethod
    def _followup_response(action: str, followup_prompt: str, skill_name: str) -> dict[str, Any]:
        return {
            "action": action,
            "followup_prompt": followup_prompt,
            "skill_name": skill_name,
            "result_type": "followup",
        }

    @staticmethod
    def _extract_followup_prompt(slash_result: dict[str, Any] | None) -> str | None:
        """Return follow-up prompt when a slash command should continue as an agent turn."""
        if not isinstance(slash_result, dict):
            return None
        if slash_result.get("result_type") != "followup":
            return None
        prompt = slash_result.get("followup_prompt")
        if not isinstance(prompt, str):
            return None
        prompt = prompt.strip()
        return prompt or None

    async def _ensure_evolution_rail_for_slash(self, mode: str) -> str | None:
        """Check evolution availability for slash commands; lazily init rail if needed.

        Returns None when the rail is (or becomes) available, or an error message string.
        """
        # 合并后演进能力在 agent 模式可用（兼容历史 agent.plan token）。
        if mode not in ("agent", "agent.plan"):
            display_mode = str(mode or "当前").strip() or "当前"
            return f"{display_mode} 模式下演进功能不可用。"
        if not self._config_cache.get("evolution", {}).get("enabled", False):
            return "演进功能未启用。"
        await self._ensure_active_evolution_rails_registered()
        if self._skill_evolution_rail is None:
            return "演进功能初始化失败。"

        # SkillCreateRail requires skill_create config
        if get_skill_create_enabled(self._config_cache):
            if self._skill_create_rail is None:
                self._skill_create_rail = self._build_skill_create_rail(self._config_cache)
        return None


    async def _handle_slash_command(
        self,
        query: Any,
        session_id: str = "default",
        mode: str = "agent",
        channel_id: str | None = None,
    ) -> dict[str, Any] | None:
        """Intercept slash commands before agent invocation.

        Returns result dict if handled, None to proceed normally.
        The dict may contain an ``approval_chunks`` list that the caller
        should forward to the frontend as separate stream events.
        """
        if not isinstance(query, str):
            return None

        # Goal slash text is a TUI convenience only. Web (and other channels)
        # must use structured ``command.goal`` / ``attach_goal``; a plain
        # chat message like "/goal set ..." stays ordinary user text.
        if str(channel_id or "").strip().lower() == "tui":
            goal_result = await self._handle_goal_slash_command(
                query,
                session_id,
            )
            if goal_result is not None:
                return goal_result

        stripped = query.strip()

        slash_result = await handle_evolution_slash_command(
            stripped,
            EvolutionSlashContext(
                mode=mode,
                session_id=session_id,
                skills_dir=str(get_agent_skills_dir()),
                evolution_enabled=bool(self._config_cache.get("evolution", {}).get("enabled", False)),
                language=self._resolve_runtime_language(),
            ),
        )
        if slash_result is not None:
            return evolution_slash_result(
                evolution_slash_command_name(stripped),
                slash_result,
                warning_phrases=REGULAR_EVOLUTION_SLASH_WARNING_PHRASES,
            )

        return None

    # Goal capability adapter -------------------------------------------------

    @staticmethod
    def _goal_record_payload(record: Any | None) -> dict[str, Any] | None:
        if record is None:
            return None
        to_dict = getattr(record, "to_dict", None)
        return to_dict() if callable(to_dict) else None

    @staticmethod
    def _format_goal_control_message(action: str, goal: dict[str, Any] | None) -> str:
        if action == "get":
            return "No goal in this session." if goal is None else f"Goal: {goal.get('objective', '')}"
        if action == "pause":
            return "Goal paused." if goal is not None else "No goal in this session."
        if action == "clear":
            return "Goal cleared." if goal is None else "Goal was not cleared."
        if action == "resume":
            return "Goal resumed." if goal is not None else "No goal in this session."
        return "Goal set." if goal is not None else "Goal was not set."

    @staticmethod
    def _record_goal_set_history_if_needed(
        request: AgentRequest,
        *,
        action: str | None,
        result_type: str | None,
        goal_payload: dict[str, Any] | None,
    ) -> None:
        """Write objective as a user history turn only after a successful set."""
        if str(action or "").strip().lower() != "set":
            return
        if result_type in {"goal_error", "goal_confirm_required", None}:
            return
        if not isinstance(goal_payload, dict):
            return
        objective = str(goal_payload.get("objective") or "").strip()
        if not objective:
            return
        params = request.params if isinstance(request.params, dict) else {}
        goal_id = str(goal_payload.get("goal_id") or "").strip() or None
        append_history_record(
            session_id=request.session_id or "default",
            request_id=request.request_id,
            channel_id=request.channel_id,
            role="user",
            content=objective,
            timestamp=time.time(),
            channel_metadata=request.metadata,
            mode=params.get("mode", "unknown"),
            extra={
                "goal_id": goal_id,
                "is_goal_objective_message": True,
            },
        )

    @staticmethod
    def _goal_completed_history_exists(session_id: str, goal_id: str) -> bool:
        """Return True when this session already persisted a completion card for goal_id."""
        message_id = f"goal-completed-{goal_id}"
        try:
            for rec in load_history_records(session_id):
                if not isinstance(rec, dict):
                    continue
                if str(rec.get("id") or "") == message_id:
                    return True
                if rec.get("is_goal_completed_message") and str(rec.get("goal_id") or "") == goal_id:
                    return True
        except Exception:
            logger.debug(
                "[JiuWenSwarmDeepAdapter] goal completed history lookup failed: session_id=%s goal_id=%s",
                session_id,
                goal_id,
                exc_info=True,
            )
        return False

    @staticmethod
    def _record_goal_completed_history_if_needed(
        *,
        session_id: str,
        channel_id: str,
        channel_metadata: dict[str, Any] | None,
        mode: str | None,
        goal_payload: dict[str, Any] | None,
    ) -> None:
        """Persist a goal-completed card once when status first becomes completed."""
        if not isinstance(goal_payload, dict):
            return
        status = goal_payload.get("status")
        status_value = getattr(status, "value", status)
        if str(status_value or "").strip().lower() != "completed":
            return
        goal_id = str(goal_payload.get("goal_id") or "").strip()
        if not goal_id:
            return
        sid = (session_id or "default").strip() or "default"
        if JiuWenSwarmDeepAdapter._goal_completed_history_exists(sid, goal_id):
            return

        evidence = ""
        last_assessment = goal_payload.get("last_assessment")
        if isinstance(last_assessment, dict):
            evidence = str(last_assessment.get("evidence") or "").strip()
        # Keep the existing frontend GoalCompletedCard wire format so history
        # restore / localStorage merge keep working without a content-parser fork.
        content = "goal.completed:" + json.dumps({"evidence": evidence}, ensure_ascii=False)
        message_id = f"goal-completed-{goal_id}"
        append_history_record(
            session_id=sid,
            request_id=message_id,
            channel_id=channel_id,
            role="assistant",
            content=content,
            timestamp=time.time(),
            channel_metadata=channel_metadata,
            mode=mode,
            extra={
                "id": message_id,
                "goal_id": goal_id,
                "is_goal_completed_message": True,
                "evidence": evidence,
            },
        )

    @staticmethod
    def _interaction_goal_updated_payload(payload: Any) -> dict[str, Any]:
        """Normalize goal updates to the public Web/TUI payload shape."""
        if not isinstance(payload, dict):
            return {"event_type": GOAL_UPDATED_EVENT_TYPE, "goal": None}
        if "goal" in payload:
            return {
                "event_type": GOAL_UPDATED_EVENT_TYPE,
                "goal": payload.get("goal"),
            }
        return {
            "event_type": GOAL_UPDATED_EVENT_TYPE,
            "goal": payload or None,
        }

    def _get_goal_manager(self) -> Any:
        if self._instance is None:
            return None
        return getattr(self._instance, "goal_manager", None)

    async def dispatch_goal_control(
        self,
        *,
        action: str,
        objective: str | None = None,
        overwrite_confirmed: bool = False,
        token_budget: int | None = None,
        max_attempts: int | None = None,
        session_id: str = "default",
    ) -> dict[str, Any] | None:
        """Public Goal control entry used by the facade/session-pool adapter."""
        return await self._dispatch_goal_control(
            action=action,
            objective=objective,
            overwrite_confirmed=overwrite_confirmed,
            token_budget=token_budget,
            max_attempts=max_attempts,
            session_id=session_id,
        )

    async def _dispatch_goal_control(
        self,
        *,
        action: str,
        objective: str | None = None,
        overwrite_confirmed: bool = False,
        token_budget: int | None = None,
        max_attempts: int | None = None,
        session_id: str = "default",
    ) -> dict[str, Any] | None:
        """Map JiuwenSwarm protocol fields to the independent Goal methods."""
        if not self._is_session_scoped_adapter:
            session_adapter = await self._get_or_create_session_adapter(session_id)
            try:
                return await session_adapter.dispatch_goal_control(
                    action=action,
                    objective=objective,
                    overwrite_confirmed=overwrite_confirmed,
                    token_budget=token_budget,
                    max_attempts=max_attempts,
                    session_id=session_id,
                )
            finally:
                await self._evict_idle_session_adapters()
        if self._instance is None:
            return None

        normalized_action = action.strip().lower()
        goal_manager = self._get_goal_manager()
        if goal_manager is None:
            return {
                "result_type": "goal_error",
                "action": normalized_action,
                "error_code": "goal_manager_not_started",
                "error": "goal manager is not started",
            }
        try:
            if normalized_action == "get":
                # Read-only status query: use the lock-free ``peek`` snapshot so a
                # long-running / stuck goal round (which holds the shared
                # interaction control lock across ``set``/``clear`` -> abort) can
                # never block a plain ``command.goal get`` up to the unary timeout.
                # ``await get()`` would serialize on that same control lock.
                peek = getattr(goal_manager, "peek", None)
                goal = peek() if callable(peek) else await goal_manager.get()
            elif normalized_action == "set":
                goal = await goal_manager.set(
                    objective or "",
                    overwrite_confirmed=overwrite_confirmed,
                    token_budget=token_budget,
                    max_attempts=max_attempts,
                )
            elif normalized_action == "pause":
                before = await goal_manager.get()
                if before is None:
                    return {
                        "result_type": "goal_error",
                        "action": normalized_action,
                        "error_code": "no_goal",
                        "error": "No goal in this session; cannot pause.",
                        "goal": None,
                    }
                before_status = before.status
                goal = await goal_manager.pause()
                goal_payload = self._goal_record_payload(goal)
                if before_status is not GoalStatus.ACTIVE:
                    status_value = getattr(before_status, "value", str(before_status))
                    return {
                        "result_type": "goal_error",
                        "action": normalized_action,
                        "error_code": "invalid_state",
                        "error": (
                            f"Goal is {status_value}; only active goals can be paused."
                        ),
                        "goal": goal_payload,
                    }
                return {
                    "result_type": "goal_control",
                    "action": normalized_action,
                    "goal": goal_payload,
                    "output": "Goal paused.",
                }
            elif normalized_action == "resume":
                before = await goal_manager.get()
                if before is None:
                    return {
                        "result_type": "goal_error",
                        "action": normalized_action,
                        "error_code": "no_goal",
                        "error": "No goal in this session; cannot resume.",
                        "goal": None,
                    }
                before_status = before.status
                if before_status is GoalStatus.ACTIVE:
                    goal_payload = self._goal_record_payload(before)
                    return {
                        "result_type": "goal_control",
                        "action": normalized_action,
                        "goal": goal_payload,
                        "output": "Goal already active.",
                    }
                if before_status not in (GoalStatus.PAUSED, GoalStatus.BLOCKED):
                    status_value = getattr(before_status, "value", str(before_status))
                    return {
                        "result_type": "goal_error",
                        "action": normalized_action,
                        "error_code": "invalid_state",
                        "error": (
                            f"Goal is {status_value}; only paused/blocked goals "
                            "can be resumed."
                        ),
                        "goal": self._goal_record_payload(before),
                    }
                goal = await goal_manager.resume()
            elif normalized_action == "clear":
                removed = await goal_manager.clear()
                if removed is None:
                    return {
                        "result_type": "goal_error",
                        "action": normalized_action,
                        "error_code": "no_goal",
                        "error": "No goal in this session; nothing to clear.",
                        "goal": None,
                        "cleared_goal": None,
                    }
                return {
                    "result_type": "goal_control",
                    "action": normalized_action,
                    "goal": None,
                    "cleared_goal": self._goal_record_payload(removed),
                    "output": "Goal cleared.",
                }
            else:
                return {
                    "result_type": "goal_error",
                    "action": normalized_action,
                    "error_code": "invalid_action",
                    "error": f"unsupported goal action: {action}",
                }
        except GoalOperationError as exc:
            if exc.code == "already_exists":
                return {
                    "result_type": "goal_confirm_required",
                    "action": normalized_action,
                    "error_code": exc.code,
                    "error": str(exc),
                    "existing_goal": self._goal_record_payload(exc.goal),
                    "requested_objective": objective,
                }
            return {
                "result_type": "goal_error",
                "action": normalized_action,
                "error_code": exc.code,
                "error": str(exc),
                "goal": self._goal_record_payload(exc.goal),
            }

        goal_payload = self._goal_record_payload(goal)
        active = goal is not None and goal.status is GoalStatus.ACTIVE
        return {
            "result_type": "goal_stream"
            if normalized_action in {"set", "resume"} and active
            else "goal_control",
            "action": normalized_action,
            "goal": goal_payload,
            "output": self._format_goal_control_message(normalized_action, goal_payload),
        }

    async def handle_goal_command_structured(
        self,
        params: dict[str, Any] | None,
        session_id: str = "default",
    ) -> dict[str, Any] | None:
        """Structured ``command.goal`` endpoint."""
        raw = params if isinstance(params, dict) else {}
        objective = raw.get("objective")
        return await self._dispatch_goal_control(
            action=str(raw.get("action", "get")),
            objective=objective if isinstance(objective, str) else None,
            overwrite_confirmed=bool(raw.get("overwrite_confirmed", False)),
            token_budget=raw.get("token_budget"),
            max_attempts=raw.get("max_attempts"),
            session_id=session_id,
        )

    async def _handle_goal_slash_command(
        self,
        query: str,
        session_id: str = "default",
    ) -> dict[str, Any] | None:
        """Translate only product syntax; the SDK receives capability calls."""
        text = query.strip()
        if not text.startswith("/goal"):
            return None
        args = text[5:].strip()
        if not args:
            return await self._dispatch_goal_control(action="get", session_id=session_id)
        lower = args.lower()
        if lower in {"pause", "resume", "clear"}:
            return await self._dispatch_goal_control(action=lower, session_id=session_id)
        if lower.startswith("set "):
            objective = args[4:].strip()
        elif lower == "set":
            objective = ""
        else:
            # ``get`` and ``stop`` are not user command words.  They remain
            # valid goal text in the documented ``/goal <objective>`` form.
            objective = args
        return await self._dispatch_goal_control(
            action="set", objective=objective, session_id=session_id
        )

    async def _send_input_with_permissions(
        self, request: AgentRequest, dispatch: SendInputRequest, *, resume_with_output: bool = False,
    ) -> Optional[InteractionOutputStream]:
        """Bind after output admission and persist only after Core accepts the resume."""
        from jiuwenswarm.common.permission_invocation import (
            persist_accepted_permission_invocation,
            prepare_permission_invocation,
        )
        from jiuwenswarm.common.invocation_context.codec import (
            INVOCATION_CONTEXT_EXTRA_KEY, invocation_context_from_dict,
        )
        from jiuwenswarm.common.permission_round_store import begin_permission_round, restore_rejected_permission_round
        from jiuwenswarm.server.request_context import await_request_cleanup, raise_if_request_cancelled

        lock = getattr(self, "_permission_input_lock", None)
        if lock is None:
            lock = asyncio.Lock()
            self._permission_input_lock = lock
        async with lock:
            binding = prepare_permission_invocation(
                request, is_new_round=self._is_fresh_turn_request(request.params),
            )
            from jiuwenswarm.common.permission_invocation import managed_permission_policy

            if binding.is_new_round and not binding.trusted_dirs and not managed_permission_policy():
                state = getattr(
                    getattr(self, "_permission_rail", None),
                    "_jiuwenswarm_runtime_trusted_dirs_state",
                    (),
                )
                if isinstance(state, (list, tuple)) and state:
                    from jiuwenswarm.agents.harness.common.rails.interrupt.interrupt_helpers import (
                        merge_permission_trusted_dirs,
                    )

                    binding = replace(binding, trusted_dirs=tuple(merge_permission_trusted_dirs(state)))
            request._permission_invocation = binding
            run_context = (dispatch.inputs.get("run") or {}).get("context") or {}
            payload = (run_context.get("extra") or {}).get(INVOCATION_CONTEXT_EXTRA_KEY)
            invocation = (
                invocation_context_from_dict(payload) if isinstance(payload, dict) else build_invocation_context(request)
            )
            invocation = replace(invocation, metadata={**invocation.metadata, **binding.metadata()})
            inputs = attach_invocation_context(dispatch.inputs, invocation)
            previous = begin_permission_round(request, binding)
            interaction_stream = None
            try:
                dispatch = replace(dispatch, inputs=inputs)
                if resume_with_output:
                    raise_if_request_cancelled()
                    interaction_stream = await self._instance.send_interrupt_input(dispatch)
                    if interaction_stream is None:
                        from jiuwenswarm.server.runtime.runtime_guard_stream import mark_rail_resume_deferred

                        mark_rail_resume_deferred(request)
                else:
                    await self._instance.send_input(dispatch)
            except Exception:
                if binding.is_new_round:
                    restore_rejected_permission_round(request, previous)
                raise
            try:
                if interaction_stream is not None:
                    raise_if_request_cancelled()
                persist_accepted_permission_invocation(request, binding)
            except (Exception, asyncio.CancelledError):
                if interaction_stream is not None:
                    try:
                        await await_request_cleanup(self._close_interaction_stream(
                            interaction_stream, abort_active_round=True,
                            session_id=request.session_id, request_id=request.request_id,
                        ))
                    except Exception:
                        logger.warning(
                            "Failed to close approval output stream request_id=%s", request.request_id, exc_info=True,
                        )
                raise
            return interaction_stream

    async def process_message_impl(
        self, request: AgentRequest, inputs: dict[str, Any]
    ) -> AgentResponse:
        """Execute a single non-streaming request and return the response.

        Args:
            request: AgentRequest 对象
            inputs: 已构建好的输入字典，包含 conversation_id 和 query

        Returns:
            AgentResponse 包含执行结果
        """
        if not self._is_session_scoped_adapter:
            session_adapter = await self._get_or_create_session_adapter(
                request.session_id,
                warmup_exclude_request_id=request.request_id,
            )
            try:
                return await session_adapter.process_message_impl(request, inputs)
            finally:
                await self._evict_idle_session_adapters()

        if self._instance is None:
            raise RuntimeError("JiuWenSwarmDeepAdapter 未初始化，请先调用 create_instance()")

        self._bind_invoke_workspace_context()
        # 新一轮普通消息不能被上一轮残留的 HITL 中断状态吃掉：并行子代理里只要有
        # 一个子代理永久挂起（子会话提前结束、答案 id 匹配不上等），父会话的
        # interrupted_tools 就会一直留着，之后每条普通消息都会被 handle_resume
        # 当成对旧中断的回答消费（症状：不管说什么都弹「询问你」且消息被吞）。
        # E2A 语义上只有带 answers/source 的 chat.send 才是作答，其余都是新一轮。
        if self._is_fresh_turn_request(request.params):
            await self._discard_stale_interrupt_for_fresh_turn(request)

        _req_model = (request.params.get("model_name") or "") if isinstance(request.params, dict) else ""
        if not self._has_valid_model_config(_req_model):
            return AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=False,
                payload={"error": "模型未正确配置，请先配置模型信息"},
                metadata=request.metadata,
            )

        session_id = request.session_id or "default"
        query = request.params.get("query", "")
        mode = request.params.get("mode", "agent")

        slash_result = await self._handle_slash_command(
            query,
            session_id,
            mode,
            channel_id=request.channel_id,
        )
        if slash_result is not None:
            result_type = slash_result.get("result_type")
            if result_type == "goal_stream":
                return AgentResponse(
                    request_id=request.request_id,
                    channel_id=request.channel_id,
                    ok=True,
                    payload={
                        "event_type": "goal.snapshot",
                        "action": slash_result.get("action"),
                        "goal": slash_result.get("goal"),
                        "message": "Goal is ready to run through a streaming request.",
                    },
                    metadata=request.metadata,
                )
            elif result_type == "goal_control":
                return AgentResponse(
                    request_id=request.request_id,
                    channel_id=request.channel_id,
                    payload={
                        "event_type": "goal.snapshot",
                        "action": slash_result.get("action"),
                        "goal": slash_result.get("goal"),
                        "cleared_goal": slash_result.get("cleared_goal"),
                    },
                    metadata=request.metadata,
                )
            elif result_type == "goal_confirm_required":
                return AgentResponse(
                    request_id=request.request_id,
                    channel_id=request.channel_id,
                    payload={
                        "event_type": "goal.confirm_required",
                        "existing_goal": slash_result.get("existing_goal"),
                        "requested_objective": slash_result.get("requested_objective"),
                    },
                    metadata=request.metadata,
                )
            elif result_type == "goal_error":
                return AgentResponse(
                    request_id=request.request_id,
                    channel_id=request.channel_id,
                    ok=False,
                    payload={
                        "event_type": ERROR_EVENT_TYPE,
                        "code": slash_result.get("error_code", "goal_error"),
                        "message": slash_result.get("error", "goal operation failed"),
                        "goal": slash_result.get("goal"),
                    },
                    metadata=request.metadata,
                )
            followup_prompt = self._extract_followup_prompt(slash_result)
            if followup_prompt is not None:
                inputs = dict(inputs)
                inputs["query"] = followup_prompt
                inputs["_invoke_turn_id"] = request.request_id
            else:
                approval_chunks = slash_result.get("approval_chunks")
                if approval_chunks:
                    payload: dict[str, Any] = {"approval_chunks": approval_chunks}
                else:
                    content = slash_result.get("output", str(slash_result))
                    payload = {
                        "content": content,
                        "source": slash_result.get("source"),
                        "slash_command": slash_result.get("slash_command"),
                        "display_level": slash_result.get("display_level"),
                    }
                return AgentResponse(
                    request_id=request.request_id,
                    channel_id=request.channel_id,
                    ok=slash_result.get("result_type") != "error",
                    payload=payload,
                    metadata=request.metadata,
                )

        cron_context_tokens = self._bind_runtime_cron_context(
            channel_id=request.channel_id,
            session_id=request.session_id,
            metadata=request.metadata,
            request_id=request.request_id,
            mode=mode,
            project_dir=(request.params.get("project_dir") if isinstance(request.params, dict) else None),
        )
        self._runtime_cron_tool_context.remember_current_binding()
        token_perm_cid = TOOL_PERMISSION_CHANNEL_ID.set((request.channel_id or "").strip())
        token_cid = CURRENT_CHANNEL_ID.set((request.channel_id or "").strip())
        token_sid = CURRENT_SESSION_ID.set((request.session_id or "").strip())
        token_perm = setup_permission_context(request)
        resolved_model = self._resolve_model_for_request(request)
        resolved_model = self._apply_model_to_react_agent(
            resolved_model,
            model_name_override=self._request_model_name_override(request),
            request=request,
        )
        self._mark_session_active(session_id)
        self._register_session_agent_task(session_id)
        # No reset_abort here (nor before dispatch below): the stream_event_rail
        # abort is epoch-scoped — a round only honours aborts requested after it
        # started (see StreamEventRail._ABORT_EPOCH_KEY), so a stale abort can
        # never kill a fresh round and no explicit reset is needed anywhere.
        image_files_token = None
        _run_span: Any = None
        collected_content: list[str] = []
        error_text: str | None = None
        interaction_stream = None
        interaction_stream_abort = True
        dynamic_expert_round = None
        # 计费终态判定标记：异常抛出路径置真（终端错误帧由 error_text 兜底判定）；
        # 用户取消（CancelledError）另记——终态按 FAILED 上报，与桌面 aborted→FAILED 同口径
        _billing_failed = False
        _billing_cancelled = False
        # invocation 在 try 内（build_invocation_context 处）才赋值；finally 的计费
        # 终态上报需要它——提前置 None 防 UnboundLocalError 掩盖原始异常
        invocation: Any = None
        # 诊断：记录非流式聚合时见过的 chunk 类型分布（排查「执行完成但未返回结果内容」）
        _chunk_type_counts: dict[str, int] = {}
        try:
            await self._update_runtime_config(
                self._RuntimeConfig(
                    session_id=session_id,
                    mode=mode,
                    request_id=request.request_id,
                    channel_id=request.channel_id,
                    request_metadata=request.metadata,
                    trusted_dirs=inputs.get("trusted_dirs"),
                    cwd=inputs.get("cwd"),
                    workspace=inputs.get("workspace_dir"),
                    project_dir=inputs.get("project_dir"),
                    supports_user_interaction=inputs.get(
                        "supports_user_interaction", True
                    ),
                    user_message_context=inputs.get("user_message_context"),
                )
            )
            inputs = dict(inputs)
            inputs = self._prepare_multimodal_image_inputs(
                request,
                inputs,
            )
            enable_read_image_multimodal = self._native_image_input_enabled(
                self._config_cache,
                resolved_model,
            )
            inputs = self._prepare_react_image_tool_prompt(
                request,
                inputs,
                enable_read_image_multimodal=enable_read_image_multimodal,
            )
            invocation = build_invocation_context(request)
            inputs = attach_invocation_context(inputs, invocation)
            # xiaoyi 渠道计费：NEW 上报（模型调用之前；slash/goal 早退已在上方 return）
            _maybe_report_xiaoyi_billing_new(request, query, invocation)
            logger.info(
                "[INVOCATION_CTX] ATTACHED invocation_id=%s request_id=%s "
                "session_id=%s channel_id=%s asyncio_task_id=%s path=non_stream",
                invocation.invocation_id,
                invocation.request_id,
                invocation.session_id,
                invocation.channel_id,
                id(asyncio.current_task()) if asyncio.current_task() else None,
            )
            from jiuwenswarm.agents.harness.common.prompt.user_prompt_builder import (
                set_current_multimodal_image_files,
            )

            image_files_token = set_current_multimodal_image_files(
                inputs.pop("_multimodal_image_files", []) or []
            )
            # Sync single-agent / coding-agent observability with current
            # config before running, and open a root span so OtelCallbackHandler
            # has a parent for LLM/tool spans (see streaming path for details).
            from jiuwenswarm.agents.harness.agent_observability import (
                close_agent_run_span,
                open_agent_run_span,
                sync_agent_observability,
            )
            sync_agent_observability()
            _run_span = open_agent_run_span(session_id=session_id, mode=mode)
            attach_goal = self._wants_attach_goal(request.params)
            dispatch_mode = self._resolve_input_dispatch_mode(request.params)
            if attach_goal:
                gm = self._get_goal_manager()
                peek = getattr(gm, "peek", None) if gm is not None else None
                record = peek() if callable(peek) else None
                status = getattr(getattr(record, "status", None), "value", getattr(record, "status", None))
                if status != "active":
                    return AgentResponse(
                        request_id=request.request_id,
                        channel_id=request.channel_id,
                        ok=True,
                        payload={"event_type": "runtime.accepted", "request_id": request.request_id},
                        metadata=request.metadata,
                    )
                interaction_stream = await self._instance.attach_output()
            elif self._should_inject_into_existing_interaction(request.params):
                if request.params.get("source") == "confirm_interrupt":
                    if not self._prepare_confirmation_resume(session_id, request.params, inputs):
                        _billing_failed = True
                        return AgentResponse(
                            request_id=request.request_id, channel_id=request.channel_id, ok=False,
                            payload={
                                "event_type": "chat.error", "code": "INTERRUPT_EXPIRED",
                                "error": "这份确认请求已失效，请重新发起任务。",
                            },
                            metadata=request.metadata,
                        )
                    dynamic_expert_round = self._dynamic_expert_rounds.get(session_id)
                # Idle → become the reader; busy → inject into the existing stream.
                interaction_stream = await self._instance.attach_output()
                from jiuwenswarm.server.request_context import raise_if_request_cancelled
                raise_if_request_cancelled()
                await self._instance.send_input(
                    SendInputRequest(
                        request_id=request.request_id,
                        inputs=inputs,
                        mode=dispatch_mode,
                    )
                )
            else:
                interaction_stream = await self._instance.attach_output()
                if interaction_stream is not None:
                    from jiuwenswarm.server.request_context import raise_if_request_cancelled
                    raise_if_request_cancelled()
                    await self._instance.send_input(
                        SendInputRequest(
                            request_id=request.request_id,
                            inputs=inputs,
                            mode=dispatch_mode,
                        )
                    )
            if interaction_stream is None:
                return AgentResponse(
                    request_id=request.request_id,
                    channel_id=request.channel_id,
                    ok=True,
                    payload={"event_type": "runtime.accepted", "request_id": request.request_id},
                    metadata=request.metadata,
                )
            chunks_seen = 0
            async for chunk in interaction_stream:
                chunks_seen += 1
                if hasattr(chunk, "type") and hasattr(chunk, "payload"):
                    _chunk_type_counts[str(chunk.type)] = (
                        _chunk_type_counts.get(str(chunk.type), 0) + 1
                    )
                    if chunk.type in ("llm_output", "answer"):
                        if isinstance(chunk.payload, dict):
                            text = str(chunk.payload.get("content") or chunk.payload.get("text") or "")
                        else:
                            text = str(chunk.payload)
                        if text:
                            collected_content.append(text)
                    else:
                        # check for error in other typed chunks (e.g. controller_output.task_failed)
                        parsed = self._parse_stream_chunk(chunk)
                        if parsed is not None:
                            event_type = str(parsed.get("event_type") or "").strip()
                            # execution.error（DeepAgent round 级异常，如模型调用失败）
                            # 与 chat.error / error 一样视为终端失败，透传其 message。
                            if event_type in ("chat.error", "error", ERROR_EVENT_TYPE):
                                err = parsed.get("error") or parsed.get("message") or ""
                                if err:
                                    error_text = str(err)
                else:
                    parsed = self._parse_stream_chunk(chunk)
                    if parsed is not None:
                        # 与 typed 分支同规：dict 形错误事件（chat.error / execution.error）
                        # 不容静默丢弃——否则"空正文 + 窄口径漏错误"会被误标合法空。
                        parsed_evt = str(parsed.get("event_type") or "").strip()
                        if parsed_evt in ("chat.error", "error", ERROR_EVENT_TYPE):
                            err = parsed.get("error") or parsed.get("message") or ""
                            if err and not error_text:
                                error_text = str(err)
                        text = parsed.get("content", "")
                        if text:
                            collected_content.append(text)
            interaction_stream_abort = False
        except asyncio.CancelledError:
            _billing_cancelled = True
            logger.info(
                "[JiuWenSwarmDeepAdapter] Agent 任务被取消: request_id=%s session_id=%s",
                request.request_id,
                session_id,
            )
            raise
        except Exception as e:
            _billing_failed = True
            logger.error("[JiuWenSwarmDeepAdapter] Agent 任务执行异常: %s", e)
            raise
        finally:
            # xiaoyi 渠道计费：上报终态 FINISH/FAILED（非流式同语义；
            # 终端错误帧经 error_text 判定；用户取消按 FAILED，与桌面 aborted 同口径）。
            _report_xiaoyi_billing_terminal(
                invocation,
                failed=_billing_terminal_failed(
                    billing_failed=_billing_failed,
                    cancelled=_billing_cancelled,
                    error_text=bool(error_text),
                ),
                hitl_pending=False,
                # 本地会话/轮次 id：供桌面计费代理把 FINISH 的 consumedPoints 广播回气泡
                local_session_id=getattr(request, "session_id", None),
                local_run_id=getattr(request, "request_id", None),
            )
            close_agent_run_span(_run_span, session_id=session_id)
            if image_files_token is not None:
                from jiuwenswarm.agents.harness.common.prompt.user_prompt_builder import (
                    reset_current_multimodal_image_files,
                )

                reset_current_multimodal_image_files(image_files_token)
            if interaction_stream is not None:
                try:
                    from jiuwenswarm.server.request_context import await_request_cleanup
                    await await_request_cleanup(self._close_interaction_stream(
                        interaction_stream,
                        session_id=session_id,
                        request_id=request.request_id,
                        abort_active_round=interaction_stream_abort,
                    ))
                except Exception:
                    logger.debug("[Goal] interaction stream close failed", exc_info=True)
            if dynamic_expert_round is not None and interaction_stream is not None:
                loop_session = getattr(self._instance, "_loop_session", None)
                pending_interrupt = loop_session.get_state(INTERRUPTION_KEY) if loop_session is not None else None
                if interaction_stream_abort or pending_interrupt is None:
                    await self._close_dynamic_expert_round(session_id, expected=dynamic_expert_round)
            self._unregister_session_agent_task(session_id)
            TOOL_PERMISSION_CHANNEL_ID.reset(token_perm_cid)
            CURRENT_CHANNEL_ID.reset(token_cid)
            CURRENT_SESSION_ID.reset(token_sid)
            cleanup_permission_context(token_perm)
            self._reset_runtime_cron_context(cron_context_tokens)
            self._unmark_session_active(session_id)

        content = "".join(collected_content) if collected_content else ""

        # 合法空标记：需正向完成证据（本轮至少有 chunk 产出），不能只凭
        # "无正文且无错误"的否定条件——零 chunk 静默死亡 / 未见错误事件的非
        # 正常收敛会被误标为合法空，把 771f6cec0 守住的"宁可报错不可沉默"
        # 翻成假成功（AI 检视 2026-11-19 P2 采纳：正向证据 + 错误采集同规）。
        empty_final_answer = not content and not error_text and chunks_seen > 0

        if empty_final_answer:
            # 非流式聚合结果为空且无错误文本——上层（如 cron 调度器）只能拿到空 content，
            # 最终显示「任务执行完成但未返回结果内容」。打出 chunk 分布定位根因。
            logger.warning(
                "[JiuWenSwarmDeepAdapter] non-stream run ended with EMPTY content: "
                "request_id=%s session_id=%s channel=%s chunks_total=%d chunk_types=%s "
                "collectable_chunks=%d error_text=%r",
                request.request_id,
                session_id,
                request.channel_id,
                sum(_chunk_type_counts.values()),
                _chunk_type_counts,
                len(collected_content),
                error_text,
            )

        if error_text:
            # 模型/round 级错误：即使已流出部分内容，也按失败返回并透传错误消息，
            # 避免 cron 等调用方误判为"执行完成但未返回结果"。
            payload: dict[str, Any] = {"error": error_text}
            if content:
                payload["content"] = content
            return AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=False,
                payload=payload,
                metadata=request.metadata,
            )

        self._mark_history_tail_synced(request.request_id)
        success_payload: dict[str, Any] = {"content": content}
        if empty_final_answer:
            success_payload["empty_final_answer"] = True
        return AgentResponse(
            request_id=request.request_id,
            channel_id=request.channel_id,
            ok=True,
            payload=success_payload,
            metadata=request.metadata,
        )

    async def process_message_stream_impl(
        self, request: AgentRequest, inputs: dict[str, Any]
    ) -> AsyncIterator[AgentResponseChunk]:
        """Execute a streaming request; yield response chunks.

        Args:
            request: AgentRequest 对象
            inputs: 已构建好的输入字典，包含 conversation_id 和 query

        Yields:
            AgentResponseChunk 流式响应块
        """
        # Start of this adapter's own share of the turn; reported on the
        # "entering runner streaming" line so the pre-dispatch work is visible.
        stream_impl_started_at = time.monotonic()
        if not self._is_session_scoped_adapter:
            session_adapter = await self._get_or_create_session_adapter(
                request.session_id,
                warmup_exclude_request_id=request.request_id,
            )
            try:
                # 委托层也拥有内层流；关闭不能依赖 async generator 的 GC。
                async with aclosing(session_adapter.process_message_stream_impl(request, inputs)) as stream:
                    async for chunk in stream:
                        yield chunk
                return
            finally:
                await self._evict_idle_session_adapters()

        if self._instance is None:
            raise RuntimeError("JiuWenSwarmDeepAdapter 未初始化，请先调用 create_instance()")

        self._bind_invoke_workspace_context()
        # 新一轮普通消息不能被上一轮残留的 HITL 中断状态吃掉：并行子代理里只要有
        # 一个子代理永久挂起（子会话提前结束、答案 id 匹配不上等），父会话的
        # interrupted_tools 就会一直留着，之后每条普通消息都会被 handle_resume
        # 当成对旧中断的回答消费（症状：不管说什么都弹「询问你」且消息被吞）。
        # E2A 语义上只有带 answers/source 的 chat.send 才是作答，其余都是新一轮。
        if self._is_fresh_turn_request(request.params):
            await self._discard_stale_interrupt_for_fresh_turn(request)

        _req_model = (request.params.get("model_name") or "") if isinstance(request.params, dict) else ""
        if not self._has_valid_model_config(_req_model):
            yield AgentResponseChunk(
                request_id=request.request_id,
                channel_id=request.channel_id,
                payload={"event_type": "chat.error", "error": "模型未正确配置，请先配置模型信息"},
                is_complete=True,
            )
            return

        session_id = request.session_id or "default"
        rid = request.request_id
        cid = request.channel_id
        query = request.params.get("query", "")
        mode = request.params.get("mode", "agent.plan")
        invocation = build_invocation_context(request)
        inputs = attach_invocation_context(inputs, invocation)
        logger.info(
            "[INVOCATION_CTX] ATTACHED invocation_id=%s request_id=%s "
            "session_id=%s channel_id=%s asyncio_task_id=%s path=stream",
            invocation.invocation_id,
            invocation.request_id,
            invocation.session_id,
            invocation.channel_id,
            id(asyncio.current_task()) if asyncio.current_task() else None,
        )
        request_metadata = request.metadata if isinstance(request.metadata, dict) else {}
        is_xiaoyi_request = (
            str(cid or "").strip().lower() == "xiaoyi"
            or bool(request_metadata.get("xiaoyi_session_id"))
            or bool(request_metadata.get("xiaoyi_task_id"))
        )
        if is_xiaoyi_request:
            logger.info(
                "[GUI_AGENT_DIAG] phase=RUNNER_STREAM_BEGIN request_id=%s "
                "session_id=%s channel_id=%s query=%r mode=%s metadata=%r",
                rid,
                session_id,
                cid,
                query,
                mode,
                request_metadata,
            )

        # 专家团 mode 防御：已绑定专家团的会话只接受 team 系 mode，
        # 显式报错、不静默改道（避免干扰 code.*/plan 组合语义）。
        from jiuwenswarm.common.mode_matrix import is_team_mode as _is_team_canonical

        if not _is_team_canonical(mode):
            from jiuwenswarm.server.runtime.session.session_metadata import (
                get_session_metadata,
            )

            _expert_md = get_session_metadata(session_id)
            if isinstance(_expert_md, dict) and str(
                _expert_md.get("expert_type") or "agent"
            ) == "team":
                yield AgentResponseChunk(
                    request_id=rid,
                    channel_id=cid,
                    payload={
                        "event_type": "chat.error",
                        "error": "该会话已绑定专家团，请使用 team 模式发起对话",
                        "code": "BAD_REQUEST",
                    },
                    is_complete=True,
                )
                return

        # Team 模式处理
        if _is_team_canonical(mode):
            from jiuwenswarm.server.runtime.agent_adapter.team_helpers import process_team_message_stream
            resolved_model = self._resolve_model_for_request(request)
            resolved_model = self._apply_model_to_react_agent(
                resolved_model,
                model_name_override=self._request_model_name_override(request),
                request=request,
            )
            inputs = self._prepare_multimodal_image_inputs(request, inputs)
            enable_read_image_multimodal = self._native_image_input_enabled(
                self._config_cache,
                resolved_model,
            )
            inputs = self._prepare_react_image_tool_prompt(
                request,
                inputs,
                enable_read_image_multimodal=enable_read_image_multimodal,
            )
            resolved_channel = str(cid or self._resolve_prompt_channel(session_id) or "web").strip() or "web"
            if self._runtime_prompt_rail:
                self._runtime_prompt_rail.set_model_name(self._resolve_model_name())
                self._runtime_prompt_rail.set_mode(mode)
                self._runtime_prompt_rail.set_session_id(session_id)
            self._write_runtime_state(
                mode=mode,
                language=self._resolve_output_language(),
                channel=resolved_channel,
                session_id=session_id,
                project_dir=inputs.get("project_dir")
                or inputs.get("cwd")
                or self._project_dir
                or self._workspace_dir,
            )

            async for chunk in process_team_message_stream(request, inputs, self._instance):
                yield chunk
            return

        # Auto-Harness 模式处理
        if mode == "auto_harness":
            if self._auto_harness_service is None:
                from jiuwenswarm.agents.harness.common.auto_harness import AutoHarnessService
                self._auto_harness_service = AutoHarnessService(
                    self._stream_event_rail,
                    agent=self._instance,
                )

            await self._update_runtime_config(
                self._RuntimeConfig(
                    session_id=session_id,
                    mode=mode,
                    request_id=request.request_id,
                    channel_id=request.channel_id,
                    request_metadata=request.metadata,
                    trusted_dirs=inputs.get("trusted_dirs"),
                    cwd=inputs.get("cwd"),
                    project_dir=inputs.get("project_dir"),
                    supports_user_interaction=inputs.get(
                        "supports_user_interaction", True
                    ),
                    user_message_context=inputs.get("user_message_context"),
                )
            )

            activate_response = request.params.get("activate_response")
            if isinstance(activate_response, dict):
                async for chunk in self._auto_harness_service.resume_activate(
                    session_id, rid, cid, activate_response
                ):
                    yield chunk
                return

            resolved_model = self._resolve_model_for_request(request)
            if self._auto_harness_service.is_activate_only_request(request, query):
                async for chunk in self._auto_harness_service.run_activate_only(
                    request, session_id, rid, query, model=resolved_model
                ):
                    yield chunk
                return
            if self._auto_harness_service.is_implement_only_request(request, query):
                async for chunk in self._auto_harness_service.run_implement_only(
                    request, session_id, rid, query, model=resolved_model
                ):
                    yield chunk
                return

            async for chunk in self._auto_harness_service.run(
                request, session_id, rid, query=query, model=resolved_model
            ):
                yield chunk
            return

        # 拦截斜杠命令 / 结构化 command.goal
        goal_stream_request = False
        goal_snapshot: dict[str, Any] | None = None
        goal_action: str | None = None
        pending_goal_op: dict[str, Any] | None = None
        attach_goal_request = self._wants_attach_goal(request.params)
        # Structured command.goal set/resume (Web/TUI): same attach→set→read path.
        # Plain chat text "/goal ..." is NOT parsed here for Web — only TUI slash.
        pending_goal_op = self._structured_goal_op_from_request(request)
        if self._should_parse_tui_goal_slash(
            pending_goal_op=pending_goal_op,
            attach_goal_request=attach_goal_request,
            channel_id=request.channel_id,
            query=query,
        ):
            intent = self._parse_goal_slash_intent(query)
            if intent is not None and intent.get("action") in {"set", "resume"}:
                # Defer set/resume until after attach_output (attach → set).
                pending_goal_op = intent
        slash_result = None
        if pending_goal_op is None and not attach_goal_request:
            slash_result = await self._handle_slash_command(
                query,
                session_id,
                mode,
                channel_id=request.channel_id,
            )
        if slash_result is not None:
            result_type = slash_result.get("result_type")
            if result_type == "goal_stream":
                # Legacy path: control already applied; attach will ensure work.
                goal_stream_request = True
                goal_snapshot = slash_result.get("goal")
                goal_action = slash_result.get("action")
            elif result_type == "goal_control":
                yield AgentResponseChunk(
                    request_id=rid,
                    channel_id=cid,
                    payload={
                        "event_type": "goal.snapshot",
                        "action": slash_result.get("action"),
                        "goal": slash_result.get("goal"),
                        "cleared_goal": slash_result.get("cleared_goal"),
                    },
                    is_complete=True,
                )
                return
            elif result_type == "goal_confirm_required":
                yield AgentResponseChunk(
                    request_id=rid,
                    channel_id=cid,
                    payload={
                        "event_type": "goal.confirm_required",
                        "existing_goal": slash_result.get("existing_goal"),
                        "requested_objective": slash_result.get("requested_objective"),
                    },
                    is_complete=True,
                )
                return
            elif result_type == "goal_error":
                yield AgentResponseChunk(
                    request_id=rid,
                    channel_id=cid,
                    payload={
                        "event_type": ERROR_EVENT_TYPE,
                        "code": slash_result.get("error_code", "goal_error"),
                        "message": slash_result.get("error", "goal operation failed"),
                        "goal": slash_result.get("goal"),
                    },
                    is_complete=True,
                )
                return
            followup_prompt = self._extract_followup_prompt(slash_result)
            if followup_prompt is not None:
                inputs = dict(inputs)
                inputs["query"] = followup_prompt
                inputs["_invoke_turn_id"] = request.request_id
            else:
                approval_chunks = slash_result.get("approval_chunks", [])
                if approval_chunks:
                    for chunk in approval_chunks:
                        yield AgentResponseChunk(
                            request_id=request.request_id,
                            channel_id=request.channel_id,
                            payload=chunk,
                            is_complete=False,
                        )
                    yield AgentResponseChunk(
                        request_id=request.request_id,
                        channel_id=request.channel_id,
                        payload={"event_type": "chat.done"},
                        is_complete=True,
                    )
                else:
                    content = slash_result.get("output", str(slash_result))
                    yield AgentResponseChunk(
                        request_id=request.request_id,
                        channel_id=request.channel_id,
                        payload={
                            "event_type": "chat.final",
                            "content": content,
                            "source": slash_result.get("source"),
                            "slash_command": slash_result.get("slash_command"),
                            "display_level": slash_result.get("display_level"),
                        },
                        is_complete=True,
                    )
                return

        has_streamed_content = False
        accumulated_text = ""
        accumulated_reasoning = ""
        had_assistant_output = False
        emitted_terminal_chat_final = False
        usage_accumulator = {
            "input_tokens": 0,
            "output_tokens": 0,
            "total_tokens": 0,
            # Prompt tokens the provider served from its KV cache. Reported as a
            # hit rate below: it is the direct read on whether the cached prefix
            # is holding steady across turns, which is what keeps a 30k-token
            # prompt from being re-processed on every message.
            "cache_tokens": 0,
            "input_cost": 0.0,
            "output_cost": 0.0,
            "total_cost": 0.0,
        }
        emitted_ask_user_request_ids: set[str] = set()

        def should_skip_duplicate_ask_user(parsed: dict | None) -> bool:
            if not isinstance(parsed, dict):
                return False
            if parsed.get("event_type") != "chat.ask_user_question":
                return False
            request_id = str(parsed.get("request_id") or "").strip()
            if not request_id:
                return False
            if request_id in emitted_ask_user_request_ids:
                return True
            emitted_ask_user_request_ids.add(request_id)
            return False

        def note_chat_payload(payload: dict[str, Any]) -> dict[str, Any]:
            nonlocal had_assistant_output, emitted_terminal_chat_final
            event_type = payload.get("event_type")
            if event_type in ("chat.delta", "chat.reasoning", "chat.final"):
                had_assistant_output = True
            if event_type == "chat.final":
                emitted_terminal_chat_final = True
                payload = dict(payload)
                _mcc = getattr(resolved_model, "model_client_config", None)
                _mc = getattr(resolved_model, "model_config", None)
                payload["model"] = getattr(_mc, "model_name", "") or ""
                payload["model_provider"] = str(getattr(_mcc, "client_provider", "") or "")
                payload["api_type"] = _api_type_for_provider(
                    getattr(_mcc, "client_provider", "")
                )
                payload["usage"] = dict(usage_accumulator)
            # Persist goal-completed cards at the stream yield choke point so
            # every goal.updated path (typed chunk / dict chunk) is covered once
            # without touching the pure payload parser.
            if event_type == GOAL_UPDATED_EVENT_TYPE:
                goal_obj = payload.get("goal")
                self._record_goal_completed_history_if_needed(
                    session_id=session_id,
                    channel_id=cid,
                    channel_metadata=request.metadata if isinstance(request.metadata, dict) else None,
                    mode=mode,
                    goal_payload=goal_obj if isinstance(goal_obj, dict) else None,
                )
            return payload

        cron_context_tokens = self._bind_runtime_cron_context(
            channel_id=request.channel_id,
            session_id=request.session_id,
            metadata=request.metadata,
            request_id=request.request_id,
            mode=mode,
            project_dir=(request.params.get("project_dir") if isinstance(request.params, dict) else None),
        )
        self._runtime_cron_tool_context.remember_current_binding()
        token_perm_cid = TOOL_PERMISSION_CHANNEL_ID.set((request.channel_id or "").strip())
        token_cid = CURRENT_CHANNEL_ID.set((request.channel_id or "").strip())
        token_sid = CURRENT_SESSION_ID.set((request.session_id or "").strip())
        token_perm = setup_permission_context(request)
        # 按请求选择模型
        resolved_model = self._resolve_model_for_request(request)
        resolved_model = self._apply_model_to_react_agent(
            resolved_model,
            model_name_override=self._request_model_name_override(request),
            request=request,
        )
        self._mark_session_active(session_id)
        self._register_session_agent_task(session_id)
        stream_consumer_cancelled = False
        image_files_token = None
        _run_span: Any = None
        _debug_logger = None
        _debug_trace_token = None  # reset token for the ContextVar-bound logger
        interaction_stream = None
        interaction_stream_abort = True
        dynamic_expert_round = None
        if self._dynamic_experts_enabled and self._is_interrupt_resume_dispatch(request.params):
            # A permission/ask-user answer resumes the same Core interaction
            # in a new stream request.
            dynamic_expert_round = self._dynamic_expert_rounds.get(session_id)
        # 计费终态判定标记：本轮是否已判定异常终态（task_failed/answer error/异常抛出）
        _billing_failed = False
        # xiaoyi 渠道计费：NEW 上报（模型调用之前；team/auto_harness/goal/slash
        # 早退分支已在上方 return，不会走到这里——NEW 只在实际开跑时发出）
        _maybe_report_xiaoyi_billing_new(request, query, invocation)
        try:
            await self._update_runtime_config(
                self._RuntimeConfig(
                    session_id=session_id,
                    mode=mode,
                    request_id=request.request_id,
                    channel_id=request.channel_id,
                    request_metadata=request.metadata,
                    trusted_dirs=inputs.get("trusted_dirs"),
                    cwd=inputs.get("cwd"),
                    workspace=inputs.get("workspace_dir"),
                    project_dir=inputs.get("project_dir"),
                    supports_user_interaction=inputs.get(
                        "supports_user_interaction", True
                    ),
                    user_message_context=inputs.get("user_message_context"),
                )
            )
            # Epoch-scoped abort makes an explicit reset unnecessary here: the
            # rewind round snapshots the epoch at its own before_invoke.
            inputs = dict(inputs)
            # 取 cancel 分支预置的 rewind session，让 core 复用其预置的 rewind history
            # 防丢上下文。None 时 core 新建 session (现状不变)。
            _runner_session = self._rewind_session.pop(
                self._resolve_interrupt_session_id(session_id), None
            )
            inputs = self._prepare_multimodal_image_inputs(
                request,
                inputs,
            )
            enable_read_image_multimodal = self._native_image_input_enabled(
                self._config_cache,
                resolved_model,
            )
            image_tool_fallback_notice = self._build_image_tool_fallback_notice(
                request,
                enable_read_image_multimodal=enable_read_image_multimodal,
                model=resolved_model,
            )
            inputs = self._prepare_react_image_tool_prompt(
                request,
                inputs,
                enable_read_image_multimodal=enable_read_image_multimodal,
            )
            if image_tool_fallback_notice is not None:
                yield AgentResponseChunk(
                    request_id=rid,
                    channel_id=cid,
                    payload=image_tool_fallback_notice,
                    is_complete=False,
                )
            from jiuwenswarm.agents.harness.common.prompt.user_prompt_builder import (
                set_current_multimodal_image_files,
            )

            image_files_token = set_current_multimodal_image_files(
                inputs.pop("_multimodal_image_files", []) or []
            )
            # Resolve debug-trace settings early: its otel_enabled drives the
            # OTel force-enable below. Best-effort (config read never raises).
            from jiuwenswarm.server.runtime.debug_trace.config import (
                resolve_debug_trace_settings,
            )
            _dbg_settings = resolve_debug_trace_settings(
                mode=mode, request_debug=bool(inputs.get("_request_debug"))
            )
            # Sync single-agent / coding-agent observability with current config
            # before running.
            from jiuwenswarm.agents.harness.agent_observability import (
                close_agent_run_span,
                open_agent_run_span,
                sync_agent_observability,
            )
            sync_agent_observability(force=_dbg_settings.otel_enabled)
            _run_span = open_agent_run_span(session_id=session_id, mode=mode)
            _otel_trace_id = ""
            _otel_span_id = ""
            if _run_span is not None:
                try:
                    _span_ctx = _run_span.get_span_context()
                    _otel_trace_id = format(_span_ctx.trace_id, "032x")
                    _otel_span_id = format(_span_ctx.span_id, "016x")
                except Exception:
                    pass
            try:
                from jiuwenswarm.server.runtime.debug_trace.context import (
                    register_debug_trace_logger,
                    set_debug_trace_logger,
                )
                from jiuwenswarm.server.runtime.debug_trace.paths import debug_trace_file
                from jiuwenswarm.server.runtime.debug_trace.stream_logger import (
                    DebugTraceLogger,
                )
                if _dbg_settings.enabled and _dbg_settings.dump_enabled:
                    _debug_logger = DebugTraceLogger(
                        file_path=debug_trace_file(mode, session_id),
                        mode=mode,
                        session_id=session_id,
                        request_id=rid,
                        settings=_dbg_settings,
                    )
                    _debug_logger.start_run(
                        input_text=inputs.get("query"),
                        otel_trace_id=_otel_trace_id,
                        otel_span_id=_otel_span_id,
                    )
                    # Publish the logger so subagent dispatch sites (TaskTool in
                    # the SDK, AgentTool in jiuwenswarm) can capture subagent
                    # streams into this same dump. asyncio.create_task copies the
                    # current ContextVar, so background subagents inherit it too.
                    _debug_trace_token = set_debug_trace_logger(_debug_logger)
                    # Also register by session_id: TaskTool.invoke runs in the
                    # DeepAgent's supervisor task (created at session setup, before
                    # any /debug request), so the per-request ContextVar above
                    # can't reach it. Dispatch sites fall back to this registry
                    # via get_debug_trace_logger_for_session.
                    register_debug_trace_logger(session_id, _debug_logger)
            except Exception as _dbg_exc:
                logger.warning("[JiuWenSwarmDeepAdapter] debug trace init failed: %s", _dbg_exc)
                _debug_logger = None

            if self._is_fresh_turn_request(request.params):
                await self._close_dynamic_expert_round(session_id)

            # Ordinary single-agent work/code/design turns share this lifecycle.
            # Fixed expert/team bindings and goal/steering retain their own path.
            if (
                self._dynamic_experts_enabled
                and self._is_dynamic_expert_single_mode(mode)
                and isinstance(query, str)
                and query.strip()
                and pending_goal_op is None
                and not attach_goal_request
                and not goal_stream_request
                and not self._should_inject_into_existing_interaction(request.params)
            ):
                from jiuwenswarm.server.runtime.session.session_metadata import get_session_metadata

                expert_binding = get_session_metadata(session_id) or {}
                if not expert_binding.get("expert_id") and not self._current_expert_id:
                    from jiuwenswarm.symphony.expert_team import DynamicExpertRound

                    dynamic_expert_round = DynamicExpertRound(
                        self._instance, query, resolved_model, session_id=session_id,
                        handoff_expert=self._handoff_confirmed_expert,
                        supports_user_interaction=inputs.get("supports_user_interaction") is not False,
                    )
                    self._dynamic_expert_rounds[session_id] = dynamic_expert_round

            async def _yield_runtime_accepted() -> AsyncIterator[AgentResponseChunk]:
                yield AgentResponseChunk(
                    request_id=rid,
                    channel_id=cid,
                    payload={"event_type": "runtime.accepted", "request_id": rid},
                    is_complete=False,
                )
                yield AgentResponseChunk(
                    request_id=rid,
                    channel_id=cid,
                    payload=None,
                    is_complete=True,
                )

            if pending_goal_op is not None:
                interaction_stream = await self._instance.attach_output()
                control = await self._dispatch_goal_control(
                    action=str(pending_goal_op.get("action") or "get"),
                    objective=pending_goal_op.get("objective")
                    if isinstance(pending_goal_op.get("objective"), str)
                    else None,
                    overwrite_confirmed=bool(pending_goal_op.get("overwrite_confirmed", False)),
                    token_budget=pending_goal_op.get("token_budget"),
                    max_attempts=pending_goal_op.get("max_attempts"),
                    session_id=session_id,
                )
                result_type = (control or {}).get("result_type")
                if result_type == "goal_confirm_required":
                    if interaction_stream is not None:
                        await interaction_stream.close(abort_active_round=False)
                        interaction_stream = None
                    yield AgentResponseChunk(
                        request_id=rid,
                        channel_id=cid,
                        payload={
                            "event_type": "goal.confirm_required",
                            "existing_goal": control.get("existing_goal"),
                            "requested_objective": control.get("requested_objective"),
                        },
                        is_complete=True,
                    )
                    interaction_stream_abort = False
                    return
                if result_type == "goal_error":
                    if interaction_stream is not None:
                        await interaction_stream.close(abort_active_round=False)
                        interaction_stream = None
                    yield AgentResponseChunk(
                        request_id=rid,
                        channel_id=cid,
                        payload={
                            "event_type": ERROR_EVENT_TYPE,
                            "code": control.get("error_code", "goal_error"),
                            "message": control.get("error", "goal operation failed"),
                            "goal": control.get("goal"),
                        },
                        is_complete=True,
                    )
                    interaction_stream_abort = False
                    return
                goal_snapshot = (control or {}).get("goal")
                goal_action = (control or {}).get("action")
                if goal_snapshot is not None:
                    yield AgentResponseChunk(
                        request_id=rid,
                        channel_id=cid,
                        payload={
                            "event_type": "goal.snapshot",
                            "action": goal_action,
                            "goal": goal_snapshot,
                        },
                        is_complete=False,
                    )
                self._record_goal_set_history_if_needed(
                    request,
                    action=goal_action if isinstance(goal_action, str) else None,
                    result_type=result_type if isinstance(result_type, str) else None,
                    goal_payload=goal_snapshot if isinstance(goal_snapshot, dict) else None,
                )
                # Only keep the lease when set/resume left an ACTIVE goal to run.
                if result_type != "goal_stream" or interaction_stream is None:
                    if interaction_stream is not None:
                        await interaction_stream.close(abort_active_round=False)
                        interaction_stream = None
                    async for chunk in _yield_runtime_accepted():
                        yield chunk
                    interaction_stream_abort = False
                    return
            elif goal_stream_request or attach_goal_request:
                if goal_snapshot is not None:
                    yield AgentResponseChunk(
                        request_id=rid,
                        channel_id=cid,
                        payload={
                            "event_type": "goal.snapshot",
                            "action": goal_action,
                            "goal": goal_snapshot,
                        },
                        is_complete=False,
                    )
                self._record_goal_set_history_if_needed(
                    request,
                    action=goal_action if isinstance(goal_action, str) else None,
                    result_type="goal_stream" if goal_stream_request else "goal_control",
                    goal_payload=goal_snapshot if isinstance(goal_snapshot, dict) else None,
                )
                if attach_goal_request:
                    gm = self._get_goal_manager()
                    peek = getattr(gm, "peek", None) if gm is not None else None
                    record = peek() if callable(peek) else None
                    status = getattr(getattr(record, "status", None), "value", getattr(record, "status", None))
                    if status != "active":
                        async for chunk in _yield_runtime_accepted():
                            yield chunk
                        interaction_stream_abort = False
                        return
                interaction_stream = await self._instance.attach_output()
                if interaction_stream is None:
                    async for chunk in _yield_runtime_accepted():
                        yield chunk
                    interaction_stream_abort = False
                    return
            elif self._should_inject_into_existing_interaction(request.params):
                if (request.params.get("source") == "confirm_interrupt"
                        and not self._prepare_confirmation_resume(session_id, request.params, inputs)):
                    # Preserve any newer plan when an old card is answered.
                    dynamic_expert_round = None
                    interaction_stream_abort = False
                    _billing_failed = True
                    yield AgentResponseChunk(
                        request_id=rid, channel_id=cid,
                        payload={
                            "event_type": "chat.error", "code": "INTERRUPT_EXPIRED",
                            "error": "这份确认请求已失效，请重新发起任务。",
                        },
                        is_complete=True,
                    )
                    return
                # 权限/输出确认续跑必须先取得新的输出租约，再让 Core 接受答复，
                # 避免旧读者关闭后暂存输出无人接收；普通确认和手机作答保持原路径。
                permission_resume = request.params.get("source") == "permission_interrupt"
                from openjiuwen.core.session.interaction.interactive_input import InteractiveInput

                resume_with_output = (
                    permission_resume
                    and isinstance(inputs.get("query"), InteractiveInput)
                    and hasattr(type(self._instance), "send_interrupt_input")
                )
                if not resume_with_output:
                    interaction_stream = await self._instance.attach_output()
                if not resume_with_output and interaction_stream is None and permission_resume:
                    from jiuwenswarm.server.runtime.runtime_guard_stream import mark_rail_resume_deferred

                    mark_rail_resume_deferred(request)
                # Last stop before the message is injected into the running
                # single-agent interaction (interrupt / HITL resume).
                server_logger.info(
                    "[AgentServer] message entering runner interaction inject: session_id=%s"
                    " request_id=%s channel_id=%s mode=%s query=%s",
                    session_id,
                    rid,
                    cid,
                    mode,
                    preview_text(inputs.get("query", "")),
                )
                from jiuwenswarm.server.request_context import raise_if_request_cancelled
                raise_if_request_cancelled()
                dispatch = SendInputRequest(
                    request_id=rid,
                    inputs=inputs,
                    mode=self._resolve_input_dispatch_mode(request.params),
                )
                if resume_with_output:
                    interaction_stream = await self._send_input_with_permissions(
                        request, dispatch, resume_with_output=True,
                    )
                else:
                    await self._instance.send_input(dispatch)
                if interaction_stream is None:
                    async for chunk in _yield_runtime_accepted():
                        yield chunk
                    interaction_stream_abort = False
                    return
            else:
                # 重建后的上下文已经在 _prepare_rewind_session_for_next_invoke 里
                # 同步回原始 session（task-loop controller 绑定的是原始 session），
                # 所以这里统一走 attach_output+send_input 的正常路径即可。
                # 之前的 rewind 分支 Runner.run_agent_streaming(session=_runner_session)
                # 会导致 stream 归属错位（core 写原始 session 的流，adapter 读
                # _runner_session 的流），从而丢掉 output/notice chunk。
                # 输出租约被旧轮悬挂时（取消竞态漏网的场景），先重放
                # interrupt 收回再走正常路径——不再静默只回
                # runtime.accepted 把本轮吞掉。
                interaction_stream = await self._reclaim_output_stream_for_new_round(
                    request, session_id
                )
                if interaction_stream is None:
                    # 收回失败：显式报错收尾（计费按 FAILED）。旧实现只回
                    # runtime.accepted 就返回，本轮零内容地「完成」，前端
                    # 表现为「本轮无响应」。
                    _billing_failed = True
                    yield AgentResponseChunk(
                        request_id=rid,
                        channel_id=cid,
                        payload={
                            "event_type": "chat.error",
                            "error": "上一轮任务仍在处理且无法停止，请稍后重试",
                            "code": "OUTPUT_LEASE_BUSY",
                        },
                        is_complete=True,
                    )
                    interaction_stream_abort = False
                    return
                # 悬空停止轮提示：只改本轮发往模型的 inputs（用户历史与计费
                # 用的是门面层已落盘的原始 query）；放在租约收回之后，本轮
                # 收回的悬挂旧轮同样计入。
                stopped_reminder = self._consume_stopped_rounds_reminder()
                if stopped_reminder is not None:
                    inputs["query"] = (
                        f"{inputs.get('query') or ''}\n\n{stopped_reminder}"
                    )
                # 顶替收尾：历史方案（!7970）在此 reset 会话级 abort 标志，
                # 但 reset 是按名清除——既清不掉重放之后的再度置位，也会
                # 误复活正在收尾的旧轮。现由 StreamEventRail 的世代化
                # abort 取代：新回合在 before_invoke 快照当前 epoch，
                # 重放 cancel 早于快照，天然免疫，无需任何显式 reset。
                server_logger.info(
                    "[AgentServer] message entering runner streaming: session_id=%s request_id=%s"
                    " channel_id=%s mode=%s prepare_ms=%.1f query=%s",
                    session_id,
                    rid,
                    cid,
                    mode,
                    (time.monotonic() - stream_impl_started_at) * 1000,
                    preview_text(inputs.get("query", "")),
                )
                from jiuwenswarm.server.request_context import raise_if_request_cancelled
                raise_if_request_cancelled()
                await self._instance.send_input(
                    SendInputRequest(
                        request_id=rid,
                        inputs=inputs,
                        mode=self._resolve_input_dispatch_mode(request.params),
                    )
                )
            run_failure: tuple[str, str] | None = None
            # Start of the wait for the runner's first chunk; every branch above
            # has either handed the message over or attached to a running round.
            runner_stream_started_at = time.monotonic()
            first_chunk_seen = False
            # A plain user-chat consumer stream (not a command.goal / attach-goal
            # stream). Only these may be hijacked by a goal round before the user
            # round produces its first visible token; used to allow a bubble
            # split even when ``prev`` is still None. Pure goal streams keep the
            # strict prev=="user" rule inside ``_begin_visible_chat_content``.
            stream_is_user_originated = (
                pending_goal_op is None
                and not attach_goal_request
                and not goal_stream_request
            )
            async for chunk in interaction_stream:
                # First chunk handed back by the runner: records the time to
                # first token for this round.
                if not first_chunk_seen:
                    first_chunk_seen = True
                    server_logger.info(
                        "[AgentServer] runner streaming first chunk: session_id=%s request_id=%s"
                        " channel_id=%s mode=%s elapsed_ms=%.1f chunk_type=%s",
                        session_id,
                        rid,
                        cid,
                        mode,
                        (time.monotonic() - runner_stream_started_at) * 1000,
                        getattr(chunk, "type", None) or type(chunk).__name__,
                    )
                # 临时计费标记：终端失败判定（与 debug 日志同一 _run_failure 口径，
                # 但独立跟踪——debug 关闭时计费终态仍准确）
                if not _billing_failed and self._run_failure(chunk) is not None:
                    _billing_failed = True
                if _debug_logger is not None:
                    _debug_logger.feed(chunk)
                    # Surface run-level terminal failures (model/task_failed,
                    # error answer) on the /debug run-end status instead of a
                    # blanket "ok"; recoverable tool_result errors stay "ok".
                    if run_failure is None:
                        run_failure = self._run_failure(chunk)
                if not (hasattr(chunk, "type") and hasattr(chunk, "payload")):
                    parsed = self._parse_stream_chunk(chunk)
                    # 解析后的终端失败帧（task_failed/answer error → chat.error）同样计入
                    if (
                        not _billing_failed
                        and isinstance(parsed, dict)
                        and parsed.get("event_type") == "chat.error"
                    ):
                        _billing_failed = True
                    # Only stamp provenance / inject split on new visible deltas.
                    # A late user-round chat.final must keep the prior content kind.
                    if isinstance(parsed, dict) and parsed.get("event_type") == "chat.delta":
                        boundary = self._begin_visible_chat_content(stream_is_user_originated)
                        if boundary is not None:
                            yield AgentResponseChunk(
                                request_id=rid,
                                channel_id=cid,
                                payload=note_chat_payload(boundary),
                                is_complete=False,
                            )
                            # Boundary closes the user bubble only; goal segment follows.
                            emitted_terminal_chat_final = False
                    parsed = self._adapt_goal_intermediate_final(parsed)
                    if parsed is not None:
                        if should_skip_duplicate_ask_user(parsed):
                            continue
                        if accumulated_text:
                            yield AgentResponseChunk(
                                request_id=rid,
                                channel_id=cid,
                                payload=note_chat_payload({"event_type": "chat.delta", "content": accumulated_text}),
                                is_complete=False,
                            )
                            accumulated_text = ""
                        if accumulated_reasoning:
                            yield AgentResponseChunk(
                                request_id=rid,
                                channel_id=cid,
                                payload=note_chat_payload({
                                    "event_type": "chat.reasoning",
                                    "content": accumulated_reasoning,
                                }),
                                is_complete=False,
                            )
                            accumulated_reasoning = ""
                        if parsed.get("event_type") == "chat.final":
                            self._stream_content_run_kind = None
                        yield AgentResponseChunk(
                            request_id=rid,
                            channel_id=cid,
                            payload=note_chat_payload(parsed),
                            is_complete=False,
                        )
                    continue

                chunk_type = chunk.type

                if chunk_type == "llm_usage":
                    logger.info(f"[JiuWenSwarmDeepAdapter] llm_usage chunk: {chunk}")
                    usage_meta = (
                        chunk.payload.get("usage_metadata", {})
                        if isinstance(chunk.payload, dict)
                        else {}
                    )
                    if isinstance(usage_meta, dict):
                        for token in (
                            "input_tokens",
                            "output_tokens",
                            "total_tokens",
                            "cache_tokens",
                        ):
                            usage_accumulator[token] += usage_meta.get(token, 0) or 0
                        for cost in ("input_cost", "output_cost", "total_cost"):
                            usage_accumulator[cost] += usage_meta.get(cost, 0.0) or 0.0
                    yield AgentResponseChunk(
                        request_id=rid,
                        channel_id=cid,
                        payload={
                            "event_type": "chat.usage_metadata",
                            "metadata": chunk.payload,
                            "session_id": session_id,
                        },
                        is_complete=False,
                    )
                    continue

                if chunk_type == "llm_reasoning":
                    content = (
                        (chunk.payload.get("content", "") or chunk.payload.get("output", ""))
                        if isinstance(chunk.payload, dict)
                        else str(chunk.payload)
                    )
                    reasoning_payload = self._stream_text_payload(
                        "chat.reasoning", content
                    )
                    if reasoning_payload is None:
                        continue
                    boundary = self._begin_visible_chat_content(stream_is_user_originated)
                    if boundary is not None:
                        yield AgentResponseChunk(
                            request_id=rid,
                            channel_id=cid,
                            payload=note_chat_payload(boundary),
                            is_complete=False,
                        )
                        emitted_terminal_chat_final = False
                    yield AgentResponseChunk(
                        request_id=rid,
                        channel_id=cid,
                        payload=note_chat_payload(reasoning_payload),
                        is_complete=False,
                    )
                    continue

                if chunk_type == "llm_output":
                    content = (
                        chunk.payload.get("content", "")
                        if isinstance(chunk.payload, dict)
                        else str(chunk.payload)
                    )
                    delta_payload = self._stream_text_payload("chat.delta", content)
                    if delta_payload is None:
                        continue
                    has_streamed_content = True
                    if accumulated_reasoning:
                        yield AgentResponseChunk(
                            request_id=rid,
                            channel_id=cid,
                            payload=note_chat_payload({
                                "event_type": "chat.reasoning",
                                "content": accumulated_reasoning,
                            }),
                            is_complete=False,
                        )
                        accumulated_reasoning = ""
                    boundary = self._begin_visible_chat_content(stream_is_user_originated)
                    if boundary is not None:
                        yield AgentResponseChunk(
                            request_id=rid,
                            channel_id=cid,
                            payload=note_chat_payload(boundary),
                            is_complete=False,
                        )
                        emitted_terminal_chat_final = False
                    yield AgentResponseChunk(
                        request_id=rid,
                        channel_id=cid,
                        payload=note_chat_payload(delta_payload),
                        is_complete=False,
                    )
                    continue

                if chunk_type == "answer":
                    if accumulated_text:
                        yield AgentResponseChunk(
                            request_id=rid,
                            channel_id=cid,
                            payload=note_chat_payload({"event_type": "chat.delta", "content": accumulated_text}),
                            is_complete=False,
                        )
                        accumulated_text = ""
                    if accumulated_reasoning:
                        yield AgentResponseChunk(
                            request_id=rid,
                            channel_id=cid,
                            payload=note_chat_payload({
                                "event_type": "chat.reasoning",
                                "content": accumulated_reasoning,
                            }),
                            is_complete=False,
                        )
                        accumulated_reasoning = ""
                    if has_streamed_content:
                        parsed = self._parse_stream_chunk(chunk, _has_streamed_content=True)
                        parsed = self._adapt_goal_intermediate_final(parsed)
                        if parsed is not None:
                            if should_skip_duplicate_ask_user(parsed):
                                continue
                            if parsed.get("event_type") == "chat.final":
                                self._stream_content_run_kind = None
                            yield AgentResponseChunk(
                                request_id=rid,
                                channel_id=cid,
                                payload=note_chat_payload(parsed),
                                is_complete=False,
                            )
                        continue
                    parsed = self._parse_stream_chunk(chunk)
                    parsed = self._adapt_goal_intermediate_final(parsed)
                    if parsed is not None:
                        if should_skip_duplicate_ask_user(parsed):
                            continue
                        if parsed.get("event_type") == "chat.final":
                            self._stream_content_run_kind = None
                        yield AgentResponseChunk(
                            request_id=rid,
                            channel_id=cid,
                            payload=note_chat_payload(parsed),
                            is_complete=False,
                        )
                    continue

                if accumulated_text:
                    yield AgentResponseChunk(
                        request_id=rid,
                        channel_id=cid,
                        payload=note_chat_payload({"event_type": "chat.delta", "content": accumulated_text}),
                        is_complete=False,
                    )
                    accumulated_text = ""
                if accumulated_reasoning:
                    yield AgentResponseChunk(
                        request_id=rid,
                        channel_id=cid,
                        payload=note_chat_payload({"event_type": "chat.reasoning", "content": accumulated_reasoning}),
                        is_complete=False,
                    )
                    accumulated_reasoning = ""
                parsed = self._parse_stream_chunk(chunk)
                parsed = self._adapt_goal_intermediate_final(parsed)
                if parsed is not None:
                    if should_skip_duplicate_ask_user(parsed):
                        continue
                    if parsed.get("event_type") == "chat.final":
                        self._stream_content_run_kind = None
                    yield AgentResponseChunk(
                        request_id=rid,
                        channel_id=cid,
                        payload=note_chat_payload(parsed),
                        is_complete=False,
                    )

            if is_xiaoyi_request:
                logger.info(
                    "[GUI_AGENT_DIAG] phase=RUNNER_STREAM_END request_id=%s "
                    "session_id=%s has_streamed_content=%s "
                    "accumulated_text=%r accumulated_reasoning=%r",
                    rid,
                    session_id,
                    has_streamed_content,
                    accumulated_text,
                    accumulated_reasoning,
                )
            if accumulated_text:
                # Same rule as _adapt_goal_intermediate_final: demote host
                # flush only when the flushed text belonged to a goal round.
                if self._should_demote_goal_intermediate_final():
                    flush_payload: dict[str, Any] = {
                        "event_type": "chat.delta",
                        "content": accumulated_text,
                        "goal_intermediate": True,
                    }
                else:
                    flush_payload = {
                        "event_type": "chat.final",
                        "content": accumulated_text,
                    }
                    self._stream_content_run_kind = None
                yield AgentResponseChunk(
                    request_id=rid,
                    channel_id=cid,
                    payload=note_chat_payload(flush_payload),
                    is_complete=False,
                )
            if accumulated_reasoning:
                yield AgentResponseChunk(
                    request_id=rid,
                    channel_id=cid,
                    payload=note_chat_payload({"event_type": "chat.reasoning", "content": accumulated_reasoning}),
                    is_complete=False,
                )

            # pause→clear (and similar): round cancelled, iterator ends without
            # a model chat.final. Synthesize a real final so the frontend can
            # stopStreaming; do not demote.
            if self._should_emit_stream_end_chat_final(
                had_assistant_output=had_assistant_output,
                emitted_terminal_chat_final=emitted_terminal_chat_final,
                emitted_ask_user_question=bool(emitted_ask_user_request_ids),
            ):
                self._stream_content_run_kind = None
                yield AgentResponseChunk(
                    request_id=rid,
                    channel_id=cid,
                    payload=note_chat_payload({
                        "event_type": "chat.final",
                        "content": "",
                    }),
                    is_complete=False,
                )

            if self._skill_evolution_rail is not None:
                task = asyncio.create_task(
                    self._watch_evolution_and_push(rid, cid, session_id)
                )
                task.add_done_callback(self._on_evolution_watcher_done)
                self._evolution_watcher_tasks.add(task)
            if _debug_logger is not None:
                if run_failure is not None:
                    _debug_logger.end_run(
                        status="error",
                        error_type=run_failure[0],
                        error_message=run_failure[1],
                    )
                else:
                    _debug_logger.end_run(status="ok")
            interaction_stream_abort = False
            if run_failure is None:
                self._mark_history_tail_synced(rid)
        except asyncio.CancelledError:
            stream_consumer_cancelled = True
            logger.info(
                "[JiuWenSwarmDeepAdapter] 流式任务被取消: request_id=%s session_id=%s",
                rid,
                session_id,
            )
            # InteractionOutputStream.close() in ``finally`` owns the targeted
            # round abort. Do not issue a second adapter-level abort here:
            # it can race with a newly attached output consumer.
            # Do not yield chat.final here: CancelledError often means the
            # consumer is already tearing down, so the frame may never reach
            # the frontend; user Stop already closes UI via interrupt_result.
            if _debug_logger is not None:
                _debug_logger.end_run(status="cancelled")
            raise
        except Exception as exc:
            _billing_failed = True
            logger.exception("[JiuWenSwarmDeepAdapter] 流式任务异常: %s", exc)
            if _debug_logger is not None:
                _debug_logger.end_run(status="error", error=exc)
            # 预置 rewind session：从 history.jsonl 重建上下文，避免下一轮
            # invoke 加载 stale checkpointer state 导致上下文丢失（与 cancel
            # 路径同一根因）。model call failure（如 408 超时）不属于 cancel
            # 路径，_rewind_session 不会被设置，下一轮会丢失当前轮次的用户
            # 消息和工具调用结果。
            await self._prepare_rewind_session_for_next_invoke(
                session_id, reason="stream_error",
            )
            error_code, error_message = self._extract_stream_error_code_message(exc)
            error_payload: dict[str, Any] = {
                "event_type": "chat.error",
                "error": str(exc),
                "error_type": type(exc).__name__,
            }
            if error_code:
                error_payload["code"] = error_code
            if error_message:
                error_payload["message"] = error_message
            yield AgentResponseChunk(
                request_id=rid,
                channel_id=cid,
                payload=error_payload,
                is_complete=False,
            )
        finally:
            # xiaoyi 渠道计费（common/billing_client.py）：一轮 query 收口，
            # 上报终态 FINISH/FAILED（经 np://claw-billing 管道由桌面主进程转发
            # fulfillment task/status/update）。
            # HITL 挂起等用户输入（ask_user 已发出）不判终态——续跑复用同
            # interaction_id/task_id（同 core），终态在续跑收口时发出。
            # 用户停止/中止（CancelledError，stream_consumer_cancelled）按 FAILED 收口，
            # 与桌面 aborted→FAILED 同口径（主动停止不按正常完成计费）。
            _report_xiaoyi_billing_terminal(
                invocation,
                failed=_billing_terminal_failed(
                    billing_failed=_billing_failed,
                    cancelled=stream_consumer_cancelled,
                ),
                hitl_pending=bool(emitted_ask_user_request_ids),
                # 本地会话/轮次 id：供桌面计费代理把 FINISH 的 consumedPoints 广播回气泡
                local_session_id=getattr(request, "session_id", None),
                local_run_id=getattr(request, "request_id", None),
            )
            close_agent_run_span(_run_span, session_id=session_id)
            if _debug_logger is not None:
                _debug_logger.flush()
            if _debug_trace_token is not None:
                from jiuwenswarm.server.runtime.debug_trace.context import (
                    reset_debug_trace_logger,
                    unregister_debug_trace_logger,
                )
                reset_debug_trace_logger(_debug_trace_token)
                unregister_debug_trace_logger(session_id)
            if image_files_token is not None:
                from jiuwenswarm.agents.harness.common.prompt.user_prompt_builder import (
                    reset_current_multimodal_image_files,
                )

                reset_current_multimodal_image_files(image_files_token)
            try:
                if interaction_stream is not None:
                    try:
                        logger.info("[JiuWenSwarmDeepAdapter] output stream close begin: request_id=%s session=%s abort=%s",
                                    rid, session_id, interaction_stream_abort)
                        from jiuwenswarm.server.request_context import await_request_cleanup
                        await await_request_cleanup(self._close_interaction_stream(
                            interaction_stream,
                            session_id=session_id,
                            request_id=request.request_id,
                            abort_active_round=interaction_stream_abort,
                        ))
                        logger.info("[JiuWenSwarmDeepAdapter] output stream close end: request_id=%s session=%s", rid, session_id)
                    except Exception:
                        logger.warning("[JiuWenSwarmDeepAdapter] output stream close failed: request_id=%s session=%s",
                                       rid, session_id, exc_info=True)
            finally:
                # Closing the output stream aborts its independent producer.
                # Do that before waiting for a planner holding the round lock.
                if dynamic_expert_round is not None:
                    # HITL ends this output stream, not the Core interaction. The
                    # approved tool call runs in the next chat.send stream.
                    keep_for_resume = (
                        bool(emitted_ask_user_request_ids)
                        and not stream_consumer_cancelled
                        and not interaction_stream_abort
                        and not _billing_failed
                    ) or (
                        self._is_interrupt_resume_dispatch(request.params)
                        and interaction_stream is None
                        and not stream_consumer_cancelled
                        and not interaction_stream_abort
                        and not _billing_failed
                    )
                    if not keep_for_resume:
                        await self._close_dynamic_expert_round(
                            session_id, expected=dynamic_expert_round
                        )
            self._unregister_session_agent_task(session_id)
            TOOL_PERMISSION_CHANNEL_ID.reset(token_perm_cid)
            CURRENT_CHANNEL_ID.reset(token_cid)
            CURRENT_SESSION_ID.reset(token_sid)
            cleanup_permission_context(token_perm)
            if not stream_consumer_cancelled:
                self._reset_runtime_cron_context(cron_context_tokens)
            # Always clean up rail state — process_interrupt's
            # _stop_session_interrupt_work sets abort flags but does NOT
            # call cleanup_session(), so skipping cleanup here would leak
            # _abort_requested / _pause_events entries on long-lived adapters.
            self._unmark_session_active(
                session_id,
                cleanup_rail=True,
            )

        summary = {
            "input_tokens": usage_accumulator["input_tokens"],
            "output_tokens": usage_accumulator["output_tokens"],
            "total_tokens": usage_accumulator["total_tokens"],
        }
        input_tokens = usage_accumulator["input_tokens"]
        if input_tokens > 0:
            cache_tokens = usage_accumulator["cache_tokens"]
            summary["cache_tokens"] = cache_tokens
            summary["cache_hit_rate"] = f"{cache_tokens / input_tokens:.1%}"
        if usage_accumulator["input_cost"] > 0:
            summary["input_cost"] = round(usage_accumulator["input_cost"], 6)
        if usage_accumulator["output_cost"] > 0:
            summary["output_cost"] = round(usage_accumulator["output_cost"], 6)
        if usage_accumulator["total_cost"] > 0:
            summary["total_cost"] = round(usage_accumulator["total_cost"], 6)

        logger.info(
            "[JiuWenSwarmDeepAdapter] llm_usage summary: request_id=%s session_id=%s usage=%s",
            rid,
            session_id,
            summary,
        )

        # 从 DeepAgent 获取上下文窗口占用率与窗口大小
        context_usage_percent: float | None = None
        context_window_tokens: int | None = None
        try:
            if self._instance is not None:
                da_usage = self._instance.get_context_usage(session_id=session_id)
                if isinstance(da_usage, dict):
                    raw_pct = da_usage.get("usage_percent", None)
                    if raw_pct is not None:
                        context_usage_percent = float(raw_pct)
                    raw_cw = da_usage.get("context_window_tokens", None)
                    if raw_cw is not None:
                        context_window_tokens = int(raw_cw)
        except Exception:
            logger.debug("[JiuWenSwarmDeepAdapter] DeepAgent.get_context_usage in usage_summary failed", exc_info=True)

        # 回退：DeepAgent 未返回 context_window_tokens 时，用 ContextUtils 解析模型上下文窗口上限
        if context_window_tokens is None:
            try:
                from openjiuwen.core.context_engine.context.context_utils import ContextUtils
                model_name = (
                    getattr(self._model_request_config, "model_name", "") or ""
                    if self._model_request_config else ""
                )
                # 与 ContextEngine 一致：显式配置的 context_window_tokens 优先于按模型名解析
                cw_override = _deep_agent_context_engine_config(self._config_cache).context_window_tokens
                cw_fallback = ContextUtils.resolve_context_max(
                    model_name=model_name,
                    fallback_context_window_tokens=cw_override,
                )
                if cw_fallback > 0:
                    context_window_tokens = cw_fallback
            except Exception:
                logger.debug("[JiuWenSwarmDeepAdapter] ContextUtils.resolve_context_max fallback failed", exc_info=True)

        if usage_accumulator["total_tokens"] > 0:
            payload: dict[str, Any] = {
                "event_type": "chat.usage_summary",
                "session_id": session_id,
                "usage": summary,
                "model": self._resolve_model_name(),
            }
            if context_usage_percent is not None:
                payload["usage_percent"] = context_usage_percent
            if context_window_tokens is not None:
                payload["context_window_tokens"] = context_window_tokens

            yield AgentResponseChunk(
                request_id=rid,
                channel_id=cid,
                payload=payload,
                is_complete=False,
            )

        yield AgentResponseChunk(
            request_id=rid,
            channel_id=cid,
            payload=None,
            is_complete=True,
        )

    @staticmethod
    def _stream_text_payload(
        event_type: str,
        content: Any,
    ) -> dict[str, Any] | None:
        """Build a text event without discarding formatting-only chunks."""
        if content is None or content == "":
            return None
        return {"event_type": event_type, "content": content}

    @staticmethod
    def _run_failure(chunk) -> tuple[str, str] | None:
        """Return ``(error_type, message)`` if *chunk* is a run-level terminal failure.

        These are failures that end the round and are surfaced to the user as a
        ``chat.error`` by :meth:`_parse_stream_chunk` — a
        ``controller_output``/``task_failed`` (e.g. model call failed) or an
        ``answer`` whose ``result_type`` is ``"error"``. Recoverable
        ``tool_result`` errors are intentionally excluded: the agent loop may
        still retry them, so they must not flip the run status.

        Used only to give the /debug ``run end`` ``status`` triage value; the
        chunk still flows through ``_parse_stream_chunk`` unchanged.
        """
        ctype = getattr(chunk, "type", None)
        payload = getattr(chunk, "payload", None)

        def _get(key, default=None):
            if isinstance(payload, dict):
                return payload.get(key, default)
            return getattr(payload, key, default)

        if ctype == "controller_output" and payload is not None:
            inner_t = getattr(payload, "type", None)
            inner_val = getattr(inner_t, "value", inner_t) if inner_t is not None else None
            if inner_val == "task_failed":
                data = getattr(payload, "data", None) or []
                msg = next(
                    (
                        getattr(item, "text", None)
                        for item in data
                        if hasattr(item, "text")
                    ),
                    None,
                )
                return "task_failed", (msg or "task failed")
            return None

        if ctype == "answer" and _get("result_type") == "error":
            out = _get("output")
            if isinstance(out, dict):
                out = out.get("output")
            return "answer_error", (str(out) if out else "task failed")

        if isinstance(chunk, dict) and chunk.get("result_type") == "error":
            return "answer_error", str(chunk.get("output") or "task failed")

        return None

    @staticmethod
    def _extract_stream_error_code_message(
        exc: BaseException,
    ) -> tuple[str | None, str | None]:
        """从模型/上游异常中尽量还原业务错误码和错误消息。"""

        def _pick(obj: Any, names: tuple[str, ...]) -> str | None:
            for name in names:
                value = getattr(obj, name, None)
                if isinstance(value, str) and value.strip():
                    return value.strip()
            return None

        outer_code = _pick(exc, ("error_code", "code"))
        outer_message = _pick(exc, ("error_message", "message"))

        body_code: str | None = None
        body_message: str | None = None
        body = getattr(exc, "body", None)
        if isinstance(body, dict):
            inner = body.get("error")
            if not isinstance(inner, dict):
                inner = body
            body_code = _pick(inner, ("code", "error_code"))
            body_message = _pick(inner, ("message", "error_message"))

        cause = getattr(exc, "cause", None)
        if cause is None:
            cause = getattr(exc, "__cause__", None)
        cause_code: str | None = None
        cause_message: str | None = None
        if cause is not None and cause is not exc:
            cause_code, cause_message = JiuWenSwarmDeepAdapter._extract_stream_error_code_message(cause)

        return (
            cause_code or body_code or outer_code,
            cause_message or body_message or outer_message,
        )

    @staticmethod
    def _extract_payload_error_code_message(payload: Any) -> tuple[str | None, str | None]:
        """从 dict/对象 payload 中提取 code/message，保持 chat.error 兼容。"""

        def _pick(obj: Any, names: tuple[str, ...]) -> str | None:
            for name in names:
                value = getattr(obj, name, None)
                if isinstance(value, str) and value.strip():
                    return value.strip()
            return None

        code = _pick(payload, ("code", "error_code"))
        message = _pick(payload, ("message", "error_message"))
        error = _pick(payload, ("error",))
        if not message and error:
            message = error

        if isinstance(payload, dict):
            inner = payload.get("error")
            if isinstance(inner, dict):
                code = code or _pick(inner, ("code", "error_code"))
                message = message or _pick(inner, ("message", "error_message"))

        return code, message

    @staticmethod
    def _extract_error_code_message_from_text(text: str) -> tuple[str | None, str | None]:
        """从模型错误文本中兜底提取 code/message，不改变 chat.error 结构。"""
        if not isinstance(text, str):
            return None, None
        import re as _re

        code_match = _re.search(r"['\"]code['\"]\s*:\s*['\"]([^'\"]+)['\"]", text)
        message_match = _re.search(
            r"['\"]message['\"]\s*:\s*['\"]([^'\"]+)['\"]", text
        )
        return (
            code_match.group(1) if code_match else None,
            message_match.group(1) if message_match else None,
        )

    @staticmethod
    def _parse_stream_chunk(
        chunk,
        *,
        _has_streamed_content: bool = False,
        _stage: str = "",
    ) -> dict | None:
        """将 SDK OutputSchema 转为前端可消费的 payload dict.

        Args:
            chunk: OutputSchema 或 dict
            _has_streamed_content: 是否已通过 llm_output 流式发送过内容
            _stage: 当前阶段名称，用于 auto_harness harness.message 事件

        Returns:
            dict  – 含 event_type 的 payload，或 None（需跳过的帧）。
        """
        try:
            if hasattr(chunk, "type") and hasattr(chunk, "payload"):
                chunk_type = chunk.type
                payload = chunk.payload

                if chunk_type == GOAL_UPDATED_EVENT_TYPE:
                    return JiuWenSwarmDeepAdapter._interaction_goal_updated_payload(payload)

                if chunk_type == ERROR_EVENT_TYPE:
                    err_payload = payload if isinstance(payload, dict) else {}
                    return {
                        "event_type": ERROR_EVENT_TYPE,
                        "code": err_payload.get("code", "execution_error"),
                        "message": err_payload.get("message", "execution error"),
                        "goal": err_payload.get("goal"),
                    }

                if chunk_type == "controller_output" and payload is not None:
                    inner_t = getattr(payload, "type", None)
                    inner_val = getattr(inner_t, "value", inner_t) if inner_t is not None else None
                    if inner_val == "task_interaction":
                        return parse_common_stream_chunk(
                            chunk,
                            _has_streamed_content=_has_streamed_content,
                        )
                    if inner_val == "task_completion":
                        return None
                    if inner_val == "task_failed":
                        error = next(
                            (item.text for item in payload.data if hasattr(item, "text")),
                            "任务执行失败",
                        )
                        error_code, error_message = (
                            JiuWenSwarmDeepAdapter._extract_payload_error_code_message(payload)
                        )
                        fallback_code, fallback_message = (
                            JiuWenSwarmDeepAdapter._extract_error_code_message_from_text(error)
                        )
                        error_code = error_code or fallback_code
                        error_message = error_message or fallback_message
                        result: dict[str, Any] = {
                            "event_type": "chat.error",
                            "error": error,
                        }
                        if error_code:
                            result["code"] = error_code
                        if error_message:
                            result["message"] = error_message
                        return result

                if chunk_type == "llm_output":
                    content = (
                        payload.get("content", "") if isinstance(payload, dict) else str(payload)
                    )
                    return JiuWenSwarmDeepAdapter._stream_text_payload(
                        "chat.delta", content
                    )

                if chunk_type == "llm_reasoning":
                    content = (
                        (payload.get("content", "") or payload.get("output", ""))
                        if isinstance(payload, dict)
                        else str(payload)
                    )
                    return JiuWenSwarmDeepAdapter._stream_text_payload(
                        "chat.reasoning", content
                    )

                if chunk_type == "content_chunk":
                    content = (
                        payload.get("content", "") if isinstance(payload, dict) else str(payload)
                    )
                    return JiuWenSwarmDeepAdapter._stream_text_payload(
                        "chat.delta", content
                    )

                if chunk_type == "answer":
                    if isinstance(payload, dict):
                        if payload.get("result_type") == "error":
                            error_code, error_message = (
                                JiuWenSwarmDeepAdapter._extract_payload_error_code_message(payload)
                            )
                            result = {
                                "event_type": "chat.error",
                                "error": payload.get("output", "未知错误"),
                            }
                            if error_code:
                                result["code"] = error_code
                            if error_message:
                                result["message"] = error_message
                            return result
                        output = payload.get("output", {})
                        content = (
                            output.get("output", "") if isinstance(output, dict) else str(output)
                        )
                        is_chunked = (
                            output.get("chunked", False) if isinstance(output, dict) else False
                        )
                    else:
                        content = str(payload)
                        is_chunked = False

                    if not content or not content.strip():
                        return None

                    if _has_streamed_content and not is_chunked:
                        return {"event_type": "chat.final", "content": content}
                    if is_chunked:
                        return {"event_type": "chat.delta", "content": content}
                    return {"event_type": "chat.final", "content": content}

                if chunk_type == "tool_call":
                    tool_info = (
                        payload.get("tool_call", payload) if isinstance(payload, dict) else payload
                    )
                    return {"event_type": "chat.tool_call", "tool_call": tool_info}

                if chunk_type == "tool_update":
                    if isinstance(payload, dict):
                        update_info = payload.get("tool_update", payload)
                        update_payload = (
                            dict(update_info)
                            if isinstance(update_info, dict)
                            else {"content": str(update_info)}
                        )
                    else:
                        update_payload = {"content": str(payload)}
                    return {
                        "event_type": "chat.tool_update",
                        **update_payload,
                    }

                if chunk_type == "tool_result":
                    if isinstance(payload, dict):
                        result_info = payload.get("tool_result", payload)
                        result_payload = {
                            "result": (
                                result_info.get("result", str(result_info))
                                if isinstance(result_info, dict)
                                else str(result_info)
                            ),
                        }
                        if isinstance(result_info, dict):
                            result_payload["tool_name"] = result_info.get(
                                "tool_name"
                            ) or result_info.get("name")
                            result_payload["tool_call_id"] = result_info.get(
                                "tool_call_id"
                            ) or result_info.get("toolCallId")
                            raw_output = result_info.get("raw_output")
                            if raw_output is None:
                                raw_output = result_info.get("rawOutput")
                            if raw_output is not None:
                                result_payload["raw_output"] = raw_output
                            for key in (
                                "status",
                                "success",
                                "is_error",
                                "error",
                                "summary",
                                "score_status",
                                "score_build",
                                "direct_display",
                                "display_format",
                                "mermaid",
                            ):
                                if key in result_info:
                                    result_payload[key] = result_info[key]
                    else:
                        result_payload = {"result": str(payload)}
                    # ask_user 校验失败（模型参数有误 / 用户空提交被拦截）时，
                    # 不要把原始 [INVALID_ARGUMENT] 细节展示给用户（会误以为用户填错）。
                    # 这里只屏蔽发往前端的展示文本；给模型自纠的详细 tool_result 在
                    # runner 上下文里保持不变。
                    if (
                        result_payload.get("tool_name") == "ask_user"
                        and isinstance(result_payload.get("result"), str)
                        and result_payload["result"].startswith("[INVALID_ARGUMENT]")
                    ):
                        result_payload["result"] = "[已跳过]"
                    return {
                        "event_type": "chat.tool_result",
                        **result_payload,
                    }

                if chunk_type == "error":
                    error_msg = (
                        payload.get("error", str(payload))
                        if isinstance(payload, dict)
                        else str(payload)
                    )
                    error_code, error_message = (
                        JiuWenSwarmDeepAdapter._extract_payload_error_code_message(payload)
                    )
                    result = {
                        "event_type": "chat.error",
                        "error": error_msg,
                    }
                    if error_code:
                        result["code"] = error_code
                    if error_message:
                        result["message"] = error_message
                    return result

                if chunk_type == "security.alert":
                    if isinstance(payload, dict):
                        return {
                            "event_type": "security.alert",
                            **payload,
                        }
                    return None

                if chunk_type == "chat.retract":
                    if isinstance(payload, dict):
                        return {
                            "event_type": "chat.retract",
                            **payload,
                        }
                    return None

                if chunk_type == "thinking":
                    return {
                        "event_type": "chat.processing_status",
                        "is_processing": True,
                        "current_task": "thinking",
                    }

                if chunk_type == "todo.updated":
                    todos = payload.get("todos", []) if isinstance(payload, dict) else []
                    return {"event_type": "todo.updated", "todos": todos}

                if chunk_type == "context.usage":
                    if isinstance(payload, dict):
                        usage_payload = {
                            "event_type": "context.usage",
                            "rate": payload.get("rate", 0),
                            "context_max": payload.get("context_max") or 0,
                            "tokens_used": payload.get("tokens_used") or 0,
                        }
                        for key in ("role", "member_name"):
                            value = payload.get(key)
                            if value is not None:
                                usage_payload[key] = value
                        return usage_payload
                    return {"event_type": "context.usage", "rate": 0}

                if chunk_type == "context.compression_state":
                    if hasattr(payload, "model_dump"):
                        state_payload = payload.model_dump(mode="json")
                    elif isinstance(payload, dict):
                        state_payload = payload
                    else:
                        state_payload = {"summary": str(payload)}
                    return {
                        "event_type": "context.compression_state",
                        **state_payload,
                    }

                if chunk_type == "chat.ask_user_question":
                    return parse_ask_user_question_payload(payload)

                if chunk_type == "chat.permission_decision":
                    if isinstance(payload, dict):
                        return {"event_type": "chat.permission_decision", **payload}
                    return None

                if chunk_type == "chat.symphony_status":
                    if isinstance(payload, dict):
                        return {
                            "event_type": "chat.symphony_status",
                            **payload,
                        }
                    return None

                if chunk_type == "__interaction__":
                    if isinstance(payload, dict) and payload.get("interaction_type") == "activate_confirm":
                        return {
                            "event_type": "harness.activate_interaction",
                            "interaction_type": "activate_confirm",
                            "interaction_id": payload.get("interaction_id", ""),
                            "extension_name": payload.get("extension_name", ""),
                            "runtime_path": payload.get("runtime_path", ""),
                            "session_runtime_path": payload.get("session_runtime_path", ""),
                            "extension_runtime_path": payload.get(
                                "extension_runtime_path", payload.get("runtime_path", "")
                            ),
                            "options": payload.get("options", ["accept", "reject"]),
                        }
                    return convert_interactions_to_ask_user_question([payload])

                # Auto-harness specific: harness.message event
                if chunk_type == "message":
                    content = (
                        payload.get("content", "")
                        if isinstance(payload, dict)
                        else str(payload)
                    )
                    # Extract stage from payload if available, fallback to _stage parameter
                    stage_from_payload = (
                        payload.get("stage", "")
                        if isinstance(payload, dict)
                        else ""
                    )
                    result: dict[str, Any] = {
                        "event_type": "harness.message",
                        "content": content,
                        "stage": stage_from_payload or _stage,
                    }
                    # Pass through stages array for dynamic stage definition
                    if isinstance(payload, dict):
                        if "stages" in payload:
                            result["stages"] = payload["stages"]
                        if "pipeline" in payload:
                            result["pipeline"] = payload["pipeline"]
                        # Pass through metadata for security alerts and other custom data
                        if "metadata" in payload:
                            result["metadata"] = payload["metadata"]
                    return result

                # Auto-harness specific: harness.stage_result event
                if chunk_type == "stage_result":
                    if isinstance(payload, dict):
                        stage = payload.get("stage", _stage)
                        return {
                            "event_type": "harness.stage_result",
                            "stage": stage,
                            "status": payload.get("status", "success"),
                            "error": payload.get("error", ""),
                            "messages": payload.get("messages", []),
                            "metrics": payload.get("metrics", {}),
                            "scope": payload.get("scope", ""),
                            "parent_stage": payload.get("parent_stage", ""),
                            "extension_stage": payload.get("extension_stage", ""),
                            "extension_name": payload.get("extension_name", ""),
                            "task_id": payload.get("task_id", ""),
                        }
                    return None

                # Auto-harness specific: harness.extension_ready event
                if chunk_type == "extension_ready":
                    if isinstance(payload, dict):
                        return {
                            "event_type": "harness.extension_ready",
                            "extension_name": payload.get("extension_name", ""),
                            "runtime_path": payload.get("runtime_path", ""),
                            "session_runtime_path": payload.get("session_runtime_path", ""),
                            "extension_runtime_path": payload.get("extension_runtime_path", ""),
                            "config_path": payload.get("config_path", ""),
                            "runtime_extensions": payload.get("runtime_extensions", []),
                            "verify_report": payload.get("verify_report", {}),
                            "components_summary": payload.get("components_summary", {}),
                        }
                    return None

                if chunk_type == "harness_session_finished":
                    if isinstance(payload, dict):
                        return {
                            "event_type": "harness.session_finished",
                            "pipeline": payload.get("pipeline", ""),
                            "status": payload.get("status", "success"),
                            "results_count": payload.get("results_count", 0),
                            "is_terminal": bool(payload.get("is_terminal", True)),
                        }
                    return {
                        "event_type": "harness.session_finished",
                        "status": "success",
                        "is_terminal": True,
                    }

                # Auto-harness specific: activate_testing_guide summary
                if chunk_type == "activate_testing_guide":
                    if isinstance(payload, dict):
                        text = payload.get("text", "")
                        if text:
                            return {"event_type": "chat.delta", "content": text}
                    return None

                if isinstance(payload, dict):
                    if "traceId" in payload or "invokeId" in payload:
                        return None
                    content = payload.get("content") or payload.get("output")
                else:
                    content = str(payload)
                return JiuWenSwarmDeepAdapter._stream_text_payload(
                    "chat.delta", content
                )

            if isinstance(chunk, dict):
                if "traceId" in chunk or "invokeId" in chunk:
                    return None
                # Interaction loop lifecycle events emitted by DeepAgent
                # (goal.updated snapshot etc.) forwarded to the TUI goal status bar.
                interaction_evt = chunk.get("type")
                if interaction_evt == GOAL_UPDATED_EVENT_TYPE:
                    return JiuWenSwarmDeepAdapter._interaction_goal_updated_payload(
                        chunk.get("payload")
                    )
                if interaction_evt == ERROR_EVENT_TYPE:
                    err_payload = chunk.get("payload")
                    err_payload = err_payload if isinstance(err_payload, dict) else {}
                    return {
                        "event_type": ERROR_EVENT_TYPE,
                        "code": err_payload.get("code", "execution_error"),
                        "message": err_payload.get("message", "execution error"),
                        "goal": err_payload.get("goal"),
                    }
                if chunk.get("result_type") == "error":
                    error_code, error_message = (
                        JiuWenSwarmDeepAdapter._extract_payload_error_code_message(chunk)
                    )
                    result = {
                        "event_type": "chat.error",
                        "error": chunk.get("output", "未知错误"),
                    }
                    if error_code:
                        result["code"] = error_code
                    if error_message:
                        result["message"] = error_message
                    return result
                output = chunk.get("output", "")
                if output:
                    return {"event_type": "chat.delta", "content": str(output)}
                return None

        except Exception:
            logger.debug("[_parse_stream_chunk] 解析异常", exc_info=True)

        return None

    async def _handle_memory_rail_by_config(self, mode: str):
        config = get_config()
        if get_memory_mode(config) != "local":
            if self._memory_rail is not None:
                await self._instance.unregister_rail(self._memory_rail)
                self._memory_rail = None
                self._memory_embedding_fingerprint = ""
            return
        if get_memory_mode(config) == "local":
            # 引擎门禁：memory.engine 未放行内置时，等同于禁用
            builtin_on = is_builtin_memory_enabled(mode, config)
            if builtin_on:
                # 开启记忆
                new_embed_fp = self._embedding_config_fingerprint(config)
                previous_embed_fp = self._memory_embedding_fingerprint
                if self._memory_rail is not None:
                    cur_memory_type = is_proactive_memory(mode, config)
                    if self._is_proactive_memory != cur_memory_type:
                        # 当前记忆类型（主动/被动）和之前注册的不一致，重新注册
                        await self._instance.unregister_rail(self._memory_rail)
                        self._memory_rail = None
                    elif self._memory_embedding_fingerprint != new_embed_fp:
                        # 记忆类型没变，但 embedding 配置（base_url/api_key/model）变了：
                        # 必须重建 rail 才能刷新 MemoryRail._embedding_config，否则换 endpoint
                        # 时 rail 仍持旧配置，新 manager 仍用旧 provider。
                        logger.info(
                            "[JiuWenSwarmDeepAdapter] embedding config changed, rebuilding MemoryRail"
                        )
                        await self._instance.unregister_rail(self._memory_rail)
                        self._memory_rail = None
                    else:
                        # 已经注册，且记忆类型与 embedding 配置均未变，无需其他操作
                        return
                if self._memory_rail is None:
                    self._memory_rail = self._build_memory_rail(mode)
                if self._memory_rail is not None:
                    # 重建（或首次注册）后记录新指纹，作为下次比对的基线
                    self._memory_embedding_fingerprint = new_embed_fp
                    try:
                        await self._instance.register_rail(self._memory_rail)
                    except Exception as e:
                        # register_rail 失败：回滚指纹与 rail，避免留下"指纹已是新值、
                        # 但 rail 未成功注册"的不一致状态——否则下次比对会认为"没变"而
                        # 走 return，让这个孤儿 rail 既不注册也不重建，记忆静默失效。
                        self._memory_embedding_fingerprint = ""
                        self._memory_rail = None
                        logger.warning(
                            "[JiuWenSwarmDeepAdapter] register MemoryRail failed: %s", e
                        )
                    else:
                        logger.info(f"[JiuWenSwarmDeepAdapter] MemoryRail registered for {mode} mode")
                        # 重建后触发延时重索引（debounce），使新 embedding 配置对历史记忆文件生效
                        if previous_embed_fp and previous_embed_fp != new_embed_fp:
                            self._schedule_memory_reindex()
            elif not builtin_on and self._memory_rail is not None:
                await self._instance.unregister_rail(self._memory_rail)
                self._memory_rail = None
                logger.info(f"[JiuWenSwarmDeepAdapter] MemoryRail unregistered for {mode} mode")

    def _build_external_memory_rail(self):
        from jiuwenswarm.agents.harness.common.memory.external_memory_builder import (
            build_external_memory_rail,
        )

        return build_external_memory_rail(
            config=get_config(),
            workspace_dir=self._workspace_dir,
            session_id=self._parent_session_id or "__default__",
        )

    async def _handle_external_memory_rail_by_config(self):
        """Keep the mounted external rail aligned with the selected provider."""
        from jiuwenswarm.agents.harness.common.memory.external_memory_config import (
            is_external_memory_enabled,
        )

        config = get_config()
        provider_name = (get_external_memory_config(config)["provider"]
                         if is_external_memory_enabled(config) else "")
        if (self._external_memory_rail_registered and provider_name
                and getattr(self, "_external_memory_provider", "") == provider_name):
            return

        if self._external_memory_rail is not None:
            # Flush the old provider before uninit, including old-celia -> celia.
            provider = getattr(self._external_memory_rail, "_provider", None)
            if provider is not None and hasattr(provider, "on_session_end"):
                try:
                    await provider.on_session_end()
                except Exception as exc:
                    logger.debug("[JiuWenSwarmDeepAdapter] on_session_end failed: %s", exc)
            if self._external_memory_rail_registered:
                await self._instance.unregister_rail(self._external_memory_rail)
            self._external_memory_rail = None
            self._external_memory_rail_registered = False
            self._external_memory_provider = ""

        if not provider_name:
            return
        rail = self._build_external_memory_rail()
        if rail is None:
            return
        try:
            await self._instance.register_rail(rail)
        except Exception as exc:
            logger.error("[JiuWenSwarmDeepAdapter] ExternalMemoryRail register failed: %s", exc)
            return
        self._external_memory_rail = rail
        self._external_memory_rail_registered = True
        self._external_memory_provider = provider_name

    async def compress_context(
            self,
            session_id: str,
            session: Any = None,
            *,
            return_state: bool = False,
    ) -> dict[str, Any]:
        """主动触发上下文压缩。

        Args:
            session_id: 会话ID
            session: Session 对象（可选）

        Returns:
            包含压缩结果的字典:
            - result: "busy" | "compressed" | "noop"
            - stats: 压缩统计信息（仅当 result == "compressed" 时）
        """
        if not self._is_session_scoped_adapter:
            session_adapter = await self._get_or_create_session_adapter(session_id)
            try:
                return await session_adapter.compress_context(
                    session_id=session_id,
                    session=session,
                    return_state=return_state,
                )
            finally:
                await self._evict_idle_session_adapters()

        if self._instance is None or self._instance.react_agent is None:
            raise ValueError("Agent instance not available")

        context_engine = self._instance.react_agent.context_engine
        react_agent = self._instance.react_agent

        context = context_engine.get_context(session_id=session_id)
        if context is None:
            return {"result": "noop", "stats": None}

        raw_total_tokens = await self._count_full_context_tokens(
            context, react_agent, session_id
        )

        compact_result = await context_engine.compress_context(
            session=session,
            session_id=session_id,
            return_state=True,
        )
        summary: str | None = None
        state: dict[str, Any] | None = None
        if isinstance(compact_result, dict):
            result = compact_result.get("result") or compact_result.get("status")
            raw_state = compact_result.get("state")
            if isinstance(raw_state, dict):
                state = raw_state
            raw_summary = compact_result.get("compact_summary")
            if raw_summary is None:
                if isinstance(state, dict):
                    raw_summary = state.get("compact_summary")
            if isinstance(raw_summary, str) and raw_summary.strip():
                summary = raw_summary.strip()
        else:
            result = compact_result

        response: dict[str, Any] = {"result": result}
        if return_state and state:
            response["state"] = state
            compact_summary = state.get("compact_summary")
            if isinstance(compact_summary, str) and compact_summary.strip():
                response["compact_summary"] = compact_summary.strip()

        if result == "compressed":
            context = context_engine.get_context(session_id=session_id)
            if context:
                total_tokens = await self._count_full_context_tokens(
                    context, react_agent, session_id
                )

                stats = context.statistic()
                response["stats"] = {
                    "total_messages": stats.total_messages,
                    "total_tokens": total_tokens,
                    "raw_total_tokens": raw_total_tokens,
                }
                if summary:
                    response["summary"] = summary
                    response.setdefault("compact_summary", summary)

        return response

    async def get_context_usage(self, session_id: str) -> dict[str, Any]:
        """获取当前上下文窗口占用统计。

        Args:
            session_id: 会话ID

        Returns:
            包含上下文使用情况统计的字典:
            - context_window_limit: 模型上下文窗口总 token 数
            - total_tokens: 当前上下文已用 token 数
            - system_prompt_tokens: 系统提示词 token 数
            - messages_tokens: 对话消息 token 数
            - tools_tokens: 工具定义 token 数
            - occupancy_rate: 占用率 (0-100)
            - message_count: 对话消息数量
            - context_occupancy: 上下文占用详情（来自 deepagent）
        """
        if not self._is_session_scoped_adapter:
            session_adapter = await self._get_or_create_session_adapter(session_id)
            try:
                return await session_adapter.get_context_usage(session_id=session_id)
            finally:
                await self._evict_idle_session_adapters()

        if self._instance is None:
            raise ValueError("Agent instance not available")

        context_engine = self._instance.react_agent.context_engine
        react_agent = self._instance.react_agent
        context = context_engine.get_context(session_id=session_id)
        if context is None:
            return {
                "context_window_limit": 0, "total_tokens": 0,
                "system_prompt_tokens": 0, "messages_tokens": 0,
                "tools_tokens": 0, "occupancy_rate": 0,
                "message_count": 0, "context_occupancy": None,
            }

        # 分项估算：直接用 context engine 的 token counter
        token_counter = context.token_counter()
        from openjiuwen.core.foundation.tool import ToolInfo

        # 系统提示词
        system_prompt = self._get_agent_system_prompt()
        if system_prompt and token_counter:
            system_prompt_tokens = token_counter.count(system_prompt) or 0
        elif system_prompt:
            system_prompt_tokens = len(system_prompt) // 4
        else:
            system_prompt_tokens = 0

        # 对话消息
        context_messages = context.get_messages() or []
        if context_messages and token_counter:
            messages_tokens = token_counter.count_messages(context_messages) or 0
        elif context_messages:
            messages_tokens = sum(len(str(msg.content)) // 4 for msg in context_messages)
        else:
            messages_tokens = 0

        # 工具定义
        tools: list[ToolInfo] = []
        if hasattr(react_agent, "ability_manager") and react_agent.ability_manager is not None:
            for card in react_agent.ability_manager.list() or []:
                if hasattr(card, "to_tool_info"):
                    tools.append(card.to_tool_info())
                elif hasattr(card, "name") and hasattr(card, "description"):
                    tools.append(ToolInfo(
                        name=card.name,
                        description=card.description or "",
                        parameters=getattr(card, "input_params", {}),
                    ))
        if tools and token_counter:
            tools_tokens = token_counter.count_tools(tools) or 0
        else:
            tools_tokens = 0

        # 总量 & 窗口限制：优先用 DeepAgent 的准确值，回退到估算
        total_tokens = system_prompt_tokens + messages_tokens + tools_tokens
        context_window_limit = 0
        occupancy_rate = 0.0
        context_occupancy = None

        try:
            usage = self._instance.get_context_usage(session_id=session_id)
            context_occupancy = usage
            # DeepAgent 的 total_tokens 来自 usage_metadata，比估算更准确
            da_total = usage.get("total_tokens", 0)
            if da_total > 0:
                total_tokens = da_total
            context_window_limit = usage.get("context_window_tokens", 0)
            occupancy_rate = usage.get("usage_percent", 0)
        except Exception as exc:
            logger.debug("[JiuWenSwarmDeepAdapter] DeepAgent.get_context_usage failed: %s", exc)
            from openjiuwen.core.context_engine.context.context_utils import ContextUtils
            model_name = (
                getattr(self._model_request_config, "model_name", "") or ""
                if self._model_request_config else ""
            )
            context_window_limit = ContextUtils.resolve_context_max(model_name=model_name)
            if context_window_limit > 0:
                occupancy_rate = round(total_tokens / context_window_limit * 100, 1)

        message_count = len(context_messages)

        return {
            "context_window_limit": context_window_limit,
            "total_tokens": total_tokens,
            "system_prompt_tokens": system_prompt_tokens,
            "messages_tokens": messages_tokens,
            "tools_tokens": tools_tokens,
            "occupancy_rate": occupancy_rate,
            "message_count": message_count,
            "context_occupancy": context_occupancy,
        }

    async def generate_recap(self, session_id: str) -> dict[str, Any]:
        """生成会话快速回顾（read-only，不修改对话历史）。

        取最近30条消息 → fast model → 1-3句摘要。
        """
        if not self._is_session_scoped_adapter:
            session_adapter = self._get_cached_session_adapter(session_id)
            if session_adapter is not None:
                try:
                    return await session_adapter.generate_recap(session_id=session_id)
                finally:
                    await self._evict_idle_session_adapters()

        from jiuwenswarm.server.runtime.agent_adapter.recap_prompts import (
            RECENT_MESSAGE_WINDOW,
            build_recap_prompt,
        )

        messages = self._get_recent_messages(session_id, window=RECENT_MESSAGE_WINDOW)
        if not messages:
            return {"status": "no_turn"}

        # 透传主 agent tools schema 保 cache key（工具执行由单轮 + tool_use 丢弃禁止）
        tools = await self._get_agent_tools(session_id)

        prompt = build_recap_prompt(memory=None, language=self._resolve_prompt_language())
        summary_text = await self._call_model_for_recap(messages, prompt, tools=tools or None)
        if not summary_text:
            return {"status": "failed", "error": "Model returned empty response"}

        return {"status": "ok", "summary": summary_text.strip()}

    def _get_recent_messages(self, session_id: str, window: int = 30) -> list[Any]:
        """从当前 agent 对话上下文中提取最近N条消息。

        查找顺序：
        1. 当前 adapter 的 context_engine（session-scoped adapter 自身或已加载的 parent）
        2. 父 adapter 查找 session-scoped child adapter 的 context_engine
           （解决 /btw 等侧查询在 parent adapter 上执行时，会话上下文在 child adapter
           中而 parent 的 context_engine 未加载该 session 的问题）
        3. 回退到从磁盘读取兼容格式的 history 文件
        """
        # --- 快速路径：当前 adapter 的 context_engine 已加载 ---
        if self._instance is not None and self._instance.react_agent is not None:
            context_engine = self._instance.react_agent.context_engine
            context = context_engine.get_context(session_id=session_id)
            if context is not None:
                try:
                    all_messages = list(context.get_messages() or [])
                    if all_messages:
                        return all_messages[-window:]
                except Exception as exc:
                    logger.debug("[JiuWenSwarmDeepAdapter] _get_recent_messages from context_engine failed: %s", exc)

        # --- 中间路径：从 session-scoped child adapter 的 context_engine 查找 ---
        # 当 /btw 等侧查询在 parent adapter 上执行时，会话上下文实际在
        # session-scoped child adapter 的内存中（context_engine），而非磁盘。
        # 直接从内存读取可避免与异步写队列的"写后读"竞态。
        if not getattr(self, "_is_session_scoped_adapter", False):
            session_adapter = self._get_cached_session_adapter(session_id)
            if session_adapter is not None:
                inst = getattr(session_adapter, "_instance", None)
                if inst is not None and getattr(inst, "react_agent", None) is not None:
                    ctx_eng = inst.react_agent.context_engine
                    ctx = ctx_eng.get_context(session_id=session_id)
                    if ctx is not None:
                        try:
                            all_msgs = list(ctx.get_messages() or [])
                            if all_msgs:
                                logger.debug(
                                    "[JiuWenSwarmDeepAdapter] _get_recent_messages: "
                                    "read %d messages from session-scoped adapter context_engine "
                                    "for session %s",
                                    len(all_msgs),
                                    session_id,
                                )
                                return all_msgs[-window:]
                        except Exception as exc:
                            logger.debug(
                                "[JiuWenSwarmDeepAdapter] _get_recent_messages "
                                "from session-scoped adapter context_engine failed: %s",
                                exc,
                            )

        # --- 回退路径：从磁盘读取兼容格式 history ---
        # 典型场景：/resume 之后，context_engine 还未加载新 session 的上下文，
        # 但磁盘上已有该 session 的历史消息。
        try:
            from types import SimpleNamespace

            records = load_history_records(session_id)
            if not records:
                logger.debug(
                    "[JiuWenSwarmDeepAdapter] _get_recent_messages: no history records on disk for session %s",
                    session_id,
                )
                return []

            # 过滤出适合 recap 的消息记录
            # 只保留 user 消息和 assistant 的最终回复 / compact summary
            recapworthy = []
            for rec in records:
                if not isinstance(rec, dict):
                    continue
                role = rec.get("role")
                content = rec.get("content")
                if not isinstance(content, str) or not content.strip():
                    continue

                if role == "user":
                    recapworthy.append(SimpleNamespace(role="user", content=content))
                elif role == "assistant":
                    # Goal-completed cards are UI-only history facts; never feed them
                    # back into model recap context.
                    if rec.get("is_goal_completed_message"):
                        continue
                    event_type = rec.get("event_type")
                    # 只包含 assistant 的最终回复和 compact summary
                    if event_type in ("chat.final", "context.compact_summary") or not event_type:
                        recapworthy.append(SimpleNamespace(role="assistant", content=content))

            if not recapworthy:
                logger.debug(
                    "[JiuWenSwarmDeepAdapter] _get_recent_messages: no recap-worthy records on disk for session %s",
                    session_id,
                )
                return []

            logger.info(
                "[JiuWenSwarmDeepAdapter] _get_recent_messages: loaded %d records from disk for session %s "
                "(context_engine fallback)",
                len(recapworthy),
                session_id,
            )
            return recapworthy[-window:]
        except Exception as exc:
            logger.debug("[JiuWenSwarmDeepAdapter] _get_recent_messages disk fallback failed: %s", exc)
            return []

    async def _get_agent_tools(self, session_id: str) -> list[Any]:
        """取主 agent 当前 tools 列表（List[ToolInfo]），用于 btw/recap 透传给模型。

        透传 tools schema 是为了与主 agent 保持 cache key 一致（openjiuwen 的
        prompt cache 布局为 tools → system → messages，tools 段缺失会破坏前缀
        匹配）。工具执行仍被禁用：btw/recap 单轮 + tool_use 检测丢弃。

        查找顺序与 _get_recent_messages 一致：先当前 adapter 的 react_agent，
        再 session-scoped child adapter（btw 在 parent 执行时 tools 在 child）。
        返回空列表表示无工具可用，调用方应按不传 tools 处理（tools or None）。
        """
        async def _from(inst: Any) -> list[Any]:
            ra = getattr(inst, "react_agent", None)
            if ra is None:
                return []
            am = getattr(ra, "ability_manager", None)
            if am is None or not callable(getattr(am, "list_tool_info", None)):
                return []
            try:
                return list(await am.list_tool_info() or [])
            except Exception as exc:
                logger.debug(
                    "[JiuWenSwarmDeepAdapter] _get_agent_tools list_tool_info failed: %s",
                    exc,
                )
                return []

        # 1) 当前 adapter
        if self._instance is not None:
            tools = await _from(self._instance)
            if tools:
                return tools

        # 2) session-scoped child adapter（btw 等侧查询在 parent 执行时 tools 在 child）
        if not getattr(self, "_is_session_scoped_adapter", False):
            session_adapter = self._get_cached_session_adapter(session_id)
            if session_adapter is not None:
                inst = getattr(session_adapter, "_instance", None)
                if inst is not None:
                    return await _from(inst)

        return []

    def _get_agent_system_prompt(self) -> str:
        """Return the current agent's system prompt, or empty string if unavailable.

        Result is cached since the system prompt is derived from project context
        (CLAUDE.md, skills, etc.) which doesn't change within a session.
        Reusing the same bytes is critical for prompt cache prefix matching.
        """
        if self._last_system_prompt:
            return self._last_system_prompt
        if self._instance is None or self._instance.react_agent is None:
            return ""
        react_agent = self._instance.react_agent
        if hasattr(react_agent, "prompt_builder") and react_agent.prompt_builder is not None:
            self._last_system_prompt = react_agent.prompt_builder.build()
            return self._last_system_prompt
        if hasattr(react_agent, "system_prompt_builder") and react_agent.system_prompt_builder is not None:
            self._last_system_prompt = react_agent.system_prompt_builder.build()
            return self._last_system_prompt
        return ""

    async def _call_model_for_recap(
        self,
        messages: list[Any],
        prompt: str,
        system_prompt: str = "",
        enable_prompt_caching: bool = True,
        tools: list[Any] | None = None,
    ) -> str | None:
        """调用 model 生成简短回答（单轮、禁工具执行）。

        - system_prompt 非空时以 SystemMessage 形式前置
        - prompt 作为最后一条 user message 追加到对话末尾
        - tools 非空时透传给模型以保 cache key（与主 agent 一致），但单轮 +
          tool_use 检测丢弃 = 工具不被执行（对齐 claude-code canUseTool:deny）
        - 不设置 temperature（继承模型默认值，与主 agent 保持一致以复用 prompt cache）

        prompt cache 策略：
        - 保持消息原始格式（保留 structured content blocks，包括 tool_use/tool_result）
        - 最后一条 pre-prompt 消息添加 cache_control: {type: "ephemeral"} marker
        - btw prompt 不添加 cache_control（skipCacheWrite — 侧问题响应不写入 cache）
        """
        from openjiuwen.core.foundation.llm.schema.message import (
            AssistantMessage,
            SystemMessage,
            UserMessage,
        )

        if self._model is None:
            logger.error("[oneshot] no model instance available")
            return None

        recap_messages: list[Any] = []

        if system_prompt:
            recap_messages.append(SystemMessage(content=system_prompt))

        for msg in messages:
            role = getattr(msg, "role", None) or ""
            content = getattr(msg, "content", None) or ""

            # Skip truly empty messages
            if isinstance(content, str) and not content.strip():
                continue
            if isinstance(content, (list, tuple)) and len(content) == 0:
                continue
            if content is None:
                continue

            # Keep original content format (string or list of structured blocks).
            # This is critical for prompt cache prefix matching — converting to
            # plain text with str() would strip tool_use/tool_result blocks and
            # break byte-identical prefix matching with the main agent's calls.
            if role == "user":
                recap_messages.append(UserMessage(content=content))
            elif role == "assistant":
                recap_messages.append(AssistantMessage(content=content))
            else:
                recap_messages.append(UserMessage(content=content))

        # Mark the last pre-prompt message for prompt caching.
        # The btw prompt itself does NOT carry a cache_control marker
        # skipCacheWrite — the side-question
        # response doesn't create a new cache entry.
        if enable_prompt_caching and recap_messages:
            _try_add_cache_control(recap_messages[-1])

        # Append btw prompt as final user message (no cache_control → skipCacheWrite)
        recap_messages.append(UserMessage(content=prompt))

        try:
            # No temperature override — inherit model default to match main agent
            # API params (thinking config is part of the Anthropic cache key).
            result = await self._model.invoke(recap_messages, tools=tools)
            # Tool-use guard: tools schema is passed only to preserve the cache
            # key (matches the main agent). Single turn + discard any tool_use
            # the model emits → tools are never executed. Aligned with
            # claude-code's canUseTool:{behavior:'deny'} + tool_use fallback.
            tool_calls = getattr(result, "tool_calls", None)
            if tool_calls:
                names = ", ".join(getattr(tc, "name", "tool") for tc in tool_calls)
                logger.info(
                    "[btw/recap] model emitted tool_use despite no-tool constraint: %s",
                    names,
                )
                return (
                    f"(模型尝试调用工具 {names} 而非直接回答。"
                    "请重新措辞或在主对话中提问。)"
                )
            content = getattr(result, "content", None) or str(result)
            # Log cache metrics for observability
            usage = getattr(result, "usage_metadata", None)
            if usage and getattr(usage, "cache_tokens", 0) > 0:
                logger.info(
                    "[btw/recap] cache hit: cache_tokens=%s, input_tokens=%s, output_tokens=%s",
                    getattr(usage, "cache_tokens", 0),
                    getattr(usage, "input_tokens", 0),
                    getattr(usage, "output_tokens", 0),
                )
            return content
        except Exception:
            logger.exception("[generate_recap] model call failed")
            return None

    async def generate_btw_answer(self, session_id: str, question: str) -> dict[str, Any]:
        """回答 /btw 侧问题：独立、无工具、单轮 LLM 查询。

        prompt cache 策略：
        - 共享主 agent 的 system prompt（项目上下文、skills、CLAUDE.md 等）
        - 保持消息原始格式（含 structured content blocks）以实现 byte-identical 前缀
        - 最后一条 pre-prompt 消息添加 cache_control marker（ephemeral）
        - btw prompt 不添加 cache_control（skipCacheWrite）
        - 透传主 agent tools schema 保 cache key，但单轮 + tool_use 丢弃 = 禁止执行
        - 不修改对话历史（read-only）

        Args:
            session_id: 会话ID
            question: 用户侧问题

        Returns:
            {"status": "ok", "answer": "..."} 或 {"status": "no_context"|"failed", ...}
        """
        from jiuwenswarm.server.runtime.agent_adapter.recap_prompts import (
            RECENT_MESSAGE_WINDOW,
            _build_btw_prompt,
        )

        # 1) 获取 system prompt（与主 agent 相同，已缓存）
        system_prompt = self._get_agent_system_prompt()

        # 2) 获取最近对话消息（保持原始格式，不做 str() 转换）
        messages = self._get_recent_messages(session_id, window=RECENT_MESSAGE_WINDOW)
        if not messages and not system_prompt:
            return {"status": "no_context"}

        # 2.5) 取主 agent tools（透传给模型以保 cache key；工具执行由单轮 +
        #      tool_use 检测丢弃禁止，对齐 claude-code canUseTool:deny）
        tools = await self._get_agent_tools(session_id)

        # 3) 构建 btw prompt（system prompt 通过 SystemMessage 传递，不嵌入文本）
        prompt = _build_btw_prompt(
            question=question,
            language=self._resolve_prompt_language(),
        )

        # 4) 调用模型 — system_prompt 作为 SystemMessage 前置，prompt 作为 UserMessage
        # enable_prompt_caching=True 启用 cache_control marker
        answer = await self._call_model_for_recap(
            messages, prompt, system_prompt=system_prompt, enable_prompt_caching=True,
            tools=tools or None,
        )
        if not answer:
            return {"status": "failed", "error": "Model returned empty response"}

        return {"status": "ok", "answer": answer.strip()}

    async def repair_model_response(self, prompt: str) -> str | None:
        """Run a focused repair prompt using the currently selected chat model."""
        if self._model is None:
            logger.warning("[JiuWenSwarmDeepAdapter] repair skipped: no model instance available")
            return None
        from openjiuwen.core.foundation.llm.schema.message import UserMessage

        result = await self._model.invoke(
            [UserMessage(content=prompt)],
            temperature=0,
        )
        content = getattr(result, "content", None)
        if isinstance(content, str):
            return content
        output = getattr(result, "output", None)
        if isinstance(output, str):
            return output
        return str(result) if result is not None else None

    async def compact_partial(
        self,
        session_id: str,
        turn_index: int,
        direction: str = "from",
    ) -> dict[str, Any]:
        """部分对话压缩 — /rewind summarize from here 的核心实现。

        从 history.json 读取消息，找到指定 turn 的 pivot 位置，将对应范围的消息
        发送给 LLM 生成结构化摘要（9 节：Primary Request, Technical Concepts,
        Files, Errors, Problem Solving, User Messages, Pending Tasks,
        Current Work, Optional Next Step）。

        Args:
            session_id: 会话ID
            turn_index: 基准 turn 号（1-based）
            direction: "from" (摘要 turn 及之后) 或 "up_to" (摘要 turn 之前)

        Returns:
            - status: "ok" | "no_turn" | "failed"
            - summary: 摘要文本
            - summarized_count: 被摘要的消息 record 数
        """
        from jiuwenswarm.agents.harness.common.session_ops_service import (
            get_agent_sessions_dir,
        )
        from jiuwenswarm.server.runtime.session.session_history import _read_history
        from jiuwenswarm.server.runtime.agent_adapter.compact_partial_prompts import (
            NO_TOOLS_PREAMBLE,
            PARTIAL_COMPACT_PROMPT,
            PARTIAL_COMPACT_UP_TO_PROMPT,
        )

        sessions_dir = get_agent_sessions_dir()
        history_path = sessions_dir / session_id / "history.json"
        history = _read_history(history_path)
        if not history:
            return {"status": "no_turn"}

        user_positions = []
        for i, record in enumerate(history):
            if record.get("role") == "user":
                user_positions.append(i)

        total_turns = len(user_positions)
        if total_turns == 0 or turn_index > total_turns:
            return {"status": "no_turn"}

        pivot_idx = user_positions[turn_index - 1]

        if direction == "from":
            messages_to_summarize = history[pivot_idx:]
        elif direction == "up_to":
            messages_to_summarize = history[:pivot_idx]
        else:
            return {"status": "failed", "error": f"unknown direction: {direction}"}

        if not messages_to_summarize:
            return {"status": "no_turn"}

        summarized_count = len(messages_to_summarize)

        prompt = (
            NO_TOOLS_PREAMBLE + PARTIAL_COMPACT_UP_TO_PROMPT
            if direction == "up_to"
            else NO_TOOLS_PREAMBLE + PARTIAL_COMPACT_PROMPT
        )

        recap_messages = self._build_messages_for_model(messages_to_summarize)
        if not recap_messages:
            return {"status": "no_turn"}

        # Add the prompt as the final user message
        from openjiuwen.core.foundation.llm.schema.message import UserMessage
        recap_messages.append(UserMessage(content=prompt))

        try:
            result = await self._model.invoke(recap_messages, temperature=0)
            raw = getattr(result, "content", None) or str(result)
        except Exception:
            logger.exception("[compact_partial] model call failed")
            return {"status": "failed", "error": "Model call failed"}

        summary = raw if isinstance(raw, str) else str(raw)
        if not summary.strip():
            return {"status": "failed", "error": "Model returned empty response"}

        # Strip <analysis> block to get clean summary
        cleaned = re.sub(r"<analysis>.*?</analysis>", "", summary, flags=re.DOTALL).strip()

        return {
            "status": "ok",
            "summary": cleaned or summary.strip(),
            "summarized_count": summarized_count,
        }

    @staticmethod
    def _build_messages_for_model(records: list[dict[str, Any]]) -> list[Any]:
        from openjiuwen.core.foundation.llm.schema.message import UserMessage, AssistantMessage

        messages: list[Any] = []
        for rec in records:
            if not isinstance(rec, dict):
                continue
            role = rec.get("role")
            content = rec.get("content")
            if not isinstance(content, str) or not content.strip():
                continue

            event_type = rec.get("event_type")
            # skip tool call/result records — they contain JSON blobs, not useful for summary
            if role == "user":
                # strip file-content blocks to save tokens
                cleaned = re.sub(r"<file-content[^>]*>.*?</file-content>", "", content, flags=re.DOTALL).strip()
                if cleaned:
                    messages.append(UserMessage(content=cleaned))
            elif role == "assistant":
                if rec.get("is_goal_completed_message"):
                    continue
                if event_type in ("chat.final", "context.compact_summary", "context.rewind_summary") or not event_type:
                    if event_type in ("context.compact_boundary",):
                        continue
                    messages.append(AssistantMessage(content=content))

        return messages

    @staticmethod
    def _build_rewind_messages_for_model(
        records: list[dict[str, Any]],
        preserve_truncated_history_summary: bool = False,
    ) -> list[Any]:
        """为 rewind 重建模型可接受的完整消息序列，保留 tool_call / tool_result。

        与 ``_build_messages_for_model``（仅供 compact/摘要使用，会跳过 tool 记录）不同，
        本函数把 ``chat.tool_call`` 还原成带 ``tool_calls`` 的 AssistantMessage，
        把 ``chat.tool_result`` 还原成 ToolMessage，保证模型报错后下一轮复盘时
        能看到完整的工具轨迹。一条「要调工具的 assistant 消息」在 history.jsonl
        里被拆成 ``chat.final``（正文）+ ``chat.tool_call``（调用），这里重新合并。
        默认跳过仅供转录的压缩记录。手工压缩会用摘要替代其覆盖的原始
        history，回放须按压缩方向与目标轮次移除被替代消息；普通自动压缩
        不截断 history，摘要仍不得与原文重复入模。
        """
        from openjiuwen.core.foundation.llm.schema.message import (
            AssistantMessage,
            ToolMessage,
            UserMessage,
        )
        from openjiuwen.core.foundation.llm.schema.tool_call import ToolCall

        # 手工压缩会物理截断 history，摘要对应真实模型输入。其他自动压缩
        # 摘要只是 transcript 副本，不能和仍然存在的原文一起重复入模。
        replay_records = records
        if preserve_truncated_history_summary:
            replay_records = []
            for rec in records:
                metadata = rec.get("compact_metadata") if isinstance(rec, dict) else None
                trigger = metadata.get("trigger") if isinstance(metadata, dict) else None
                if (
                    not isinstance(rec, dict)
                    or rec.get("event_type") != "context.compact_summary"
                    or trigger != "manual_rewind"
                ):
                    replay_records.append(rec)
                    continue

                try:
                    turn_index = int(metadata.get("turn_index", 0))
                    summarized_count = int(metadata.get("summarized_messages", 0))
                except (TypeError, ValueError):
                    turn_index, summarized_count = 0, 0
                direction = metadata.get("direction")
                user_positions = [
                    index for index, previous in enumerate(replay_records)
                    if isinstance(previous, dict) and previous.get("role") == "user"
                ]
                cut = None
                if (
                    direction == "up_to" and summarized_count > 0
                    and turn_index == len(user_positions) + 1
                ):
                    cut = 0
                elif direction == "from" and summarized_count > 0 and turn_index > 0:
                    # 原文仍完整时 turn_index 指向被替代段的首条 user；
                    # 已物理截断时只剩其前一轮 user，不能误删更早的对话。
                    target_position = turn_index - 1
                    if target_position < len(user_positions):
                        cut = user_positions[target_position]
                    elif target_position == len(user_positions):
                        cut = len(replay_records)
                if cut is not None:
                    replay_records = replay_records[:cut]
                replay_records.append(rec)

        # 单个 tool_result 的最大回放长度，避免把超大文件内容塞回上下文。
        _MAX_TOOL_RESULT_CHARS = 4000

        messages: list[Any] = []
        i = 0
        n = len(replay_records)
        while i < n:
            rec = replay_records[i]
            if not isinstance(rec, dict):
                i += 1
                continue

            role = rec.get("role")
            event_type = rec.get("event_type")
            request_id = rec.get("request_id")
            compact_metadata = rec.get("compact_metadata")
            compact_trigger = (
                compact_metadata.get("trigger")
                if isinstance(compact_metadata, dict) else None
            )
            is_truncated_history_summary = (
                event_type == "context.compact_summary"
                and compact_trigger == "manual_rewind"
            )
            if event_type == "context.compact_boundary" or (
                (
                    event_type == "context.compact_summary"
                    or rec.get("transcript_only")
                    or rec.get("is_compact_summary")
                )
                and not (
                    preserve_truncated_history_summary
                    and is_truncated_history_summary
                )
            ):
                i += 1
                continue

            # 用户消息
            if role == "user":
                content = rec.get("content")
                content = content if isinstance(content, str) else ""
                cleaned = re.sub(
                    r"<file-content[^>]*>.*?</file-content>",
                    "",
                    content,
                    flags=re.DOTALL,
                ).strip()
                if cleaned:
                    messages.append(UserMessage(content=cleaned))
                i += 1
                continue

            # 工具结果 -> ToolMessage
            if event_type == "chat.tool_result":
                tool_call_id = str(rec.get("tool_call_id") or "")
                result = rec.get("result")
                if isinstance(result, (dict, list)):
                    result = json.dumps(result, ensure_ascii=False)
                result = str(result or "")
                if len(result) > _MAX_TOOL_RESULT_CHARS:
                    result = result[:_MAX_TOOL_RESULT_CHARS] + "…[truncated]"
                if tool_call_id:
                    messages.append(
                        ToolMessage(content=result, tool_call_id=tool_call_id)
                    )
                i += 1
                continue

            # 工具调用（一轮可能并行多个，合并成一条带 tool_calls 的 assistant 消息）
            if role == "assistant" and event_type == "chat.tool_call":
                tool_calls: list[ToolCall] = []
                j = i
                while (
                    j < n
                    and isinstance(replay_records[j], dict)
                    and replay_records[j].get("event_type") == "chat.tool_call"
                ):
                    tc = replay_records[j].get("tool_call") or {}
                    if isinstance(tc, dict):
                        tool_calls.append(
                            ToolCall(
                                id=str(tc.get("tool_call_id") or ""),
                                type="function",
                                name=str(tc.get("name") or ""),
                                arguments=str(tc.get("arguments") or ""),
                            )
                        )
                    j += 1

                # 工具调用前的 chat.final（同 request_id）是这条 assistant 消息的正文
                text = ""
                if i > 0 and isinstance(replay_records[i - 1], dict):
                    prev = replay_records[i - 1]
                    if (
                        prev.get("event_type") == "chat.final"
                        and prev.get("request_id") == request_id
                    ):
                        prev_content = prev.get("content")
                        text = prev_content if isinstance(prev_content, str) else ""

                if tool_calls:
                    messages.append(AssistantMessage(content=text, tool_calls=tool_calls))
                i = j
                continue

            # assistant 普通文本 / 摘要
            if role == "assistant":
                if rec.get("is_goal_completed_message"):
                    i += 1
                    continue
                if event_type in (
                    "chat.final", "context.compact_summary", "context.rewind_summary",
                ) or not event_type:
                    # 该 chat.final 后紧跟同 request 的 tool_call 时，正文归 tool_call 消息，
                    # 这里跳过，避免重复出现两条相邻 assistant 消息。
                    nxt = replay_records[i + 1] if i + 1 < n else None
                    if (
                        event_type == "chat.final"
                        and isinstance(nxt, dict)
                        and nxt.get("event_type") == "chat.tool_call"
                        and nxt.get("request_id") == request_id
                    ):
                        i += 1
                        continue
                    content = rec.get("content")
                    content = content if isinstance(content, str) else ""
                    if content.strip():
                        messages.append(AssistantMessage(content=content))
                i += 1
                continue

            i += 1

        return messages

    async def _count_full_context_tokens(
        self,
        context: Any,
        react_agent: Any,
        session_id: str,
    ) -> int:
        """计算完整上下文的 token 数（包含 system messages + context messages + tools）。
        Args:
            context: ModelContext 对象
            react_agent: ReActAgent 对象
            session_id: 会话ID

        Returns:
            完整上下文的 token 总数
        """
        from openjiuwen.core.foundation.tool import ToolInfo

        token_counter = context.token_counter()
        total_tokens = 0

        # 1. 计算系统消息的 tokens
        system_prompt = self._get_agent_system_prompt()

        if system_prompt:
            if token_counter is not None:
                total_tokens += token_counter.count(system_prompt)
            else:
                total_tokens += len(system_prompt) // 4

        # 2. 计算对话消息的 tokens
        context_messages = context.get_messages()
        if context_messages:
            if token_counter is not None:
                total_tokens += token_counter.count_messages(context_messages)
            else:
                total_tokens += sum(len(str(msg.content)) // 4 for msg in context_messages)

        # 3. 计算工具定义的 tokens
        tools: list[ToolInfo] = []
        if hasattr(react_agent, "ability_manager") and react_agent.ability_manager is not None:
            for card in react_agent.ability_manager.list() or []:
                if hasattr(card, "to_tool_info"):
                    tools.append(card.to_tool_info())
                elif hasattr(card, "name") and hasattr(card, "description"):
                    tools.append(ToolInfo(
                        name=card.name,
                        description=card.description or "",
                        parameters=getattr(card, "input_params", {}),
                    ))

        if tools and token_counter is not None:
            total_tokens += token_counter.count_tools(tools)

        return total_tokens

    async def _watch_evolution_and_push(self, rid: str, cid: str, session_id: str) -> None:
        """Poll passive evolution events and push progress, approval, and terminal status."""
        from jiuwenswarm.server.gateway_push import WebSocketGatewayPushTransport

        push_context = EvolutionPushContext(
            transport=WebSocketGatewayPushTransport(),
            channel_id=cid,
            session_id=session_id,
        )

        async def _push_status(status: str, stage: str, message: str = "") -> None:
            await push_evolution_status(
                push_context,
                build_evolution_status_update(rid, status, stage, message),
                build_server_push_message,
                include_payload_request_id=False,
            )

        async def _push_approval(evt) -> None:
            await push_evolution_event(
                push_context,
                rid,
                evt,
                build_server_push_message,
            )

        async def _cleanup_evolution_rail() -> None:
            if self._skill_evolution_rail is None:
                return
            try:
                await self._skill_evolution_rail.cleanup_background_tasks()
            except Exception as exc:
                logger.warning(
                    "[JiuWenSwarmDeepAdapter] evolution cleanup failed: request_id=%s "
                    "session_id=%s error=%s",
                    rid,
                    session_id,
                    exc,
                )

        try:
            if self._skill_evolution_rail is None:
                return
            if not self._skill_evolution_rail.signal_trigger:
                return

            active = False
            last_event_at = time.monotonic()
            event_timeout_sec = resolve_evolution_event_timeout_sec(
                self._skill_evolution_rail,
                fallback_sec=TEAM_EVOLUTION_EVENT_TIMEOUT_SEC,
            )

            while True:
                if self._skill_evolution_rail is None:
                    return
                if not self._skill_evolution_rail.signal_trigger:
                    if active:
                        await _push_status("end", "hidden", "")
                    await _cleanup_evolution_rail()
                    return

                events = await self._skill_evolution_rail.drain_pending_approval_events(wait=False) or []
                if not events:
                    idle_for = time.monotonic() - last_event_at
                    if idle_for >= event_timeout_sec:
                        logger.warning(
                            "[JiuWenSwarmDeepAdapter] evolution watcher timed out: "
                            "request_id=%s session_id=%s idle_for=%.1fs",
                            rid,
                            session_id,
                            idle_for,
                        )
                        if active:
                            message = (
                                f"Evolution analysis timed out after "
                                f"{event_timeout_sec:.0f}s without host events"
                            )
                            await _push_status("end", "hidden", message)
                        await _cleanup_evolution_rail()
                        return
                    await asyncio.sleep(TEAM_EVOLUTION_IDLE_SLEEP_SEC)
                    continue
                last_event_at = time.monotonic()

                visible_progress_statuses = visible_evolution_progress_from_events(events)
                just_started_with_progress = None
                if not active:
                    start_progress_statuses = visible_regular_evolution_start_progress(
                        visible_progress_statuses
                    )
                    if start_progress_statuses:
                        just_started_with_progress = start_progress_statuses[0]

                if just_started_with_progress is not None:
                    start_stage = just_started_with_progress.stage
                    start_message = just_started_with_progress.message
                    await _push_status("start", start_stage, start_message)
                    active = True

                await push_evolution_progress(
                    push_context,
                    rid,
                    events,
                    parse_stream_chunk=self._parse_stream_chunk,
                    build_push_message=build_server_push_message,
                )

                progress_statuses_to_push = visible_progress_statuses
                if just_started_with_progress is not None:
                    progress_statuses_to_push = [
                        progress_status
                        for progress_status in visible_progress_statuses
                        if progress_status is not just_started_with_progress
                    ]
                for progress_status in progress_statuses_to_push:
                    if progress_status.terminal:
                        continue
                    await _push_status("progress", progress_status.stage, progress_status.message)

                approval_events = [evt for evt in events if is_evolution_approval_event(evt)]
                if approval_events:
                    if not active:
                        await _push_status("start", "approval_required", "")
                        active = True
                    for evt in approval_events:
                        await _push_approval(evt)
                    await _push_status("end", "approval_required", "")
                    await _cleanup_evolution_rail()
                    return

                outcomes = [
                    evolution_outcome_from_event(evt)
                    for evt in events
                    if is_evolution_outcome_event(evt)
                ]
                if outcomes:
                    outcome = outcomes[-1]
                    stage = str(outcome.get("status") or "completed").strip().lower()
                    message = str(outcome.get("message") or "")
                    if stage in TEAM_EVOLUTION_HIDDEN_TERMINAL_STAGES:
                        end_stage = "hidden"
                    else:
                        end_stage = stage or "completed"
                    if (
                        not active
                        and (
                            end_stage == "hidden"
                            or end_stage in TEAM_EVOLUTION_NOOP_STAGES
                        )
                    ):
                        await _cleanup_evolution_rail()
                        return
                    if not active:
                        await _push_status("start", end_stage, message)
                        active = True
                    await _push_status(
                        "end",
                        end_stage,
                        message or "Evolution analysis completed",
                    )
                    await _cleanup_evolution_rail()
                    return

                terminal_progress = [
                    terminal
                    for terminal in (team_evolution_terminal_progress(evt) for evt in events)
                    if terminal is not None
                ]
                if terminal_progress:
                    terminal = terminal_progress[-1]
                    end_stage = terminal_stage(terminal) or "no_evolution_generated"
                    if end_stage in TEAM_EVOLUTION_HIDDEN_TERMINAL_STAGES:
                        end_stage = "hidden"
                    if (
                        not active
                        and (
                            end_stage == "hidden"
                            or end_stage in TEAM_EVOLUTION_NOOP_STAGES
                        )
                    ):
                        await _cleanup_evolution_rail()
                        return
                    if not active:
                        await _push_status(
                            "start",
                            end_stage,
                            str(terminal.get("message") or ""),
                        )
                        active = True
                    await _push_status(
                        "end",
                        end_stage,
                        str(terminal.get("message") or ""),
                    )
                    await _cleanup_evolution_rail()
                    return
        except asyncio.CancelledError:
            try:
                await _cleanup_evolution_rail()
            finally:
                raise
        except Exception as exc:
            logger.warning("[JiuWenSwarmDeepAdapter] evolution watcher failed: %s", exc)
            try:
                await _push_status("end", "hidden", "")
            except Exception:
                pass

    def _on_evolution_watcher_done(self, task: asyncio.Task) -> None:
        """Callback when an evolution watcher task completes.

        Discards the task from the tracking set and logs any exception.
        """
        self._evolution_watcher_tasks.discard(task)
        try:
            task.result()
        except Exception as exc:
            logger.warning("[JiuWenSwarmDeepAdapter] evolution watcher task exception: %s", exc)

    @staticmethod
    def _is_approval_event(evt) -> bool:
        """Check whether an OutputSchema event is an approval request."""
        evt_type = getattr(evt, "type", "")
        if evt_type == "chat.ask_user_question":
            return True
        if hasattr(evt, "payload") and isinstance(evt.payload, dict):
            return evt.payload.get("event_type") == "chat.ask_user_question"
        return False

    async def try_start_dreaming(self, busy_checker: Callable[[], bool] | None = None) -> None:
        if self._dreaming_started:
            return
        try:
            from jiuwenswarm.agents.harness.common.memory.dreaming import start_dreaming
            from jiuwenswarm.common.utils import get_agent_sessions_dir
            sessions_dir = str(get_agent_sessions_dir() or "")
            mode = getattr(self, "_dreaming_mode", "agent")
            output_name = "memory" if mode == "agent" else "coding_memory"
            base_dir = getattr(self, "_agent_workspace_dir", None) or self._workspace_dir
            output_dir = os.path.join(base_dir, output_name)
            orch = await start_dreaming(
                sessions_dir=sessions_dir,
                output_dir=output_dir,
                mode=mode,
                busy_checker=busy_checker,
            )
            self._dreaming_started = orch is not None
        except Exception as exc:
            logger.warning("[JiuWenSwarmDeepAdapter] start_dreaming failed: %s", exc)

    async def try_stop_dreaming(self) -> None:
        if not self._dreaming_started:
            return
        try:
            from jiuwenswarm.agents.harness.common.memory.dreaming import stop_dreaming
            mode = getattr(self, "_dreaming_mode", "agent")
            await stop_dreaming(mode=mode)
            self._dreaming_started = False
        except Exception as exc:
            logger.warning("[JiuWenSwarmDeepAdapter] stop_dreaming failed: %s", exc)


def _agent_def_to_subagent_config(
    agent_def: AgentDefinition,
    model: Any,
    workspace: str,
    model_cache: dict[str, Any] | None = None,
) -> SubAgentConfig:
    """将 AgentDefinition 转换为 SubAgentConfig，用于 SubagentRail 注册。

    Args:
        agent_def: 自定义 agent 定义（来自 .jiuwenswarm/agents/*.md）
        model: 父 agent 的 Model 实例（作为默认模型）
        workspace: 工作空间路径
        model_cache: 模型缓存字典（用于按名称查找指定模型）
    """
    from openjiuwen.harness.schema.config import SubAgentConfig

    # Resolve model: if agent_def specifies a model name, look it up in cache
    resolved_model = model
    if agent_def.model and isinstance(model_cache, dict):
        resolved_model = model_cache.get(agent_def.model, model)

    # Build tool list: merge allowed tools and disallowed_tools
    tools: list[str] = list(agent_def.tools) if agent_def.tools else ["*"]
    if agent_def.disallowed_tools and tools != ["*"]:
        tools = [t for t in tools if t not in agent_def.disallowed_tools]

    # A stable id keeps ``create_deep_agent`` on its get-or-create path for this
    # sub-agent's SysOperation: the id is derived from the card, and the default
    # ``AgentCard.id`` is a fresh uuid, so leaving it unset made every Agent-tool
    # invocation register another SysOperation plus its ~16 derived tools in the
    # process-global resource manager, never to be reclaimed. Same-named
    # definitions carry the same permissions, so sharing one instance is safe.
    card = AgentCard(
        name=agent_def.name,
        id=f"subagent_{agent_def.name}",
        description=agent_def.description,
    )

    return SubAgentConfig(
        agent_card=card,
        system_prompt=agent_def.prompt,
        tools=tools,
        model=resolved_model,
        skills=agent_def.skills,
        max_iterations=agent_def.max_iterations,
        enable_task_loop=True,
    )


def _load_custom_subagents(
    workspace_dir: str,
    subagents_cfg: dict | None,
    model: Any,
    workspace: str,
    logger_name: str,
    **kwargs: Any,
) -> list[Any]:
    """从 AgentConfigService 加载自定义 agent 并转换为 SubAgentConfig 列表。

    通用逻辑，同时被 JiuWenSwarmDeepAdapter 和 JiuWenSwarmCodeAdapter 使用。

    Args:
        workspace_dir: 工作空间目录路径
        subagents_cfg: 子 agent 配置字典
        model: 模型配置
        workspace: 工作空间路径
        logger_name: 日志记录器名称
        **kwargs: 额外参数，支持 model_cache 等
    """
    from jiuwenswarm.server.runtime.agent_config_service import AgentConfigService

    _logger = logging.getLogger(logger_name)
    agent_service = AgentConfigService(workspace_dir)
    model_cache: dict | None = kwargs.get("model_cache")
    result: list[Any] = []
    for agent_def in agent_service.list_agents():
        if agent_def.source == "builtin":
            continue
        subagent_cfg = subagents_cfg.get(agent_def.name) if isinstance(subagents_cfg, dict) else None
        # 只有显式 enabled: true 才加载
        if not (isinstance(subagent_cfg, dict) and bool(subagent_cfg.get("enabled", False))):
            continue
        custom_spec = _agent_def_to_subagent_config(agent_def, model, workspace, model_cache)
        custom_spec.factory_kwargs = {"auto_create_workspace": False}
        result.append(custom_spec)
        _logger.info("loaded custom agent '%s' from %s", agent_def.name, agent_def.source)
    return result


# === [JiuWenSwarm patch] subagent streaming and sandbox defaults ===========
# 子代理创建后按 config.yaml 的 sandbox.enabled 设置本地路径检查。
# 调用方：create_subagent 补丁，以及自定义 Agent 的 create_deep_agent。
# - false：restrict_to_sandbox=False，不拦截工作区外路径。
# - true：restrict_to_sandbox=True。
#   general-purpose 另把 sandbox_root 设为主 workspace，才能读共享 skills/。
#   若不放宽，它的回退目录是 sub_agents/<id>。
#   其它类型只打开检查，不改 sandbox_root。
def _jws_sync_subagent_sandbox(sub, subagent_type: str, shared_root: str | None = None) -> None:
    """Align a sub-agent's local path check with ``sandbox.enabled``."""
    # pylint: disable=protected-access
    try:
        sysop = getattr(getattr(sub, "_deep_config", None), "sys_operation", None)
        wc = getattr(sysop, "_run_config", None)
        if wc is None or not hasattr(wc, "restrict_to_sandbox"):
            return
        enabled = bool(get_sandbox_runtime().get("enabled"))
        wc.restrict_to_sandbox = enabled
        if not enabled:
            logger.info(
                "[JiuWenSwarm] sandbox disabled, subagent %s path check off",
                subagent_type,
            )
            return
        if (
            subagent_type == "general-purpose"
            and shared_root
            and hasattr(wc, "sandbox_root")
        ):
            wc.sandbox_root = [str(shared_root)]
            sub_ws = getattr(getattr(sub, "_deep_config", None), "workspace", None)
            cwd_root = getattr(sub_ws, "root_path", None) if sub_ws else None
            logger.info(
                "[JiuWenSwarm] sandbox enabled, widened general-purpose "
                "subagent sandbox to %s (cwd stays %s)",
                shared_root,
                cwd_root,
            )
            return
        logger.info(
            "[JiuWenSwarm] sandbox enabled, subagent %s path check on",
            subagent_type,
        )
    except Exception:
        logger.warning("[JiuWenSwarm] sync subagent sandbox failed", exc_info=True)
    # pylint: enable=protected-access


class _SubagentStreamingRail(AgentRail):
    """Use ReAct's native stream accumulation while keeping invoke's result.

    The desktop gateway can return empty messages for non-streaming calls.
    Set the core's streaming flag on the inner model-call context, not the
    outer DeepAgent context, so tool rounds and resumes use the same path.
    """

    async def before_model_call(self, ctx: AgentCallbackContext) -> None:
        ctx.extra["_streaming"] = True


def _jws_install_subagent_runtime_patch() -> None:
    # DeepAgent 已在模块级导入(顶部 `from openjiuwen.harness import DeepAgent`),
    # 此处直接复用,避免函数内重复 import 造成同名遮蔽(huawei-redefined-outer-name)。
    if getattr(DeepAgent, "_jws_subagent_runtime", False):
        return
    _orig_create_subagent = DeepAgent.create_subagent

    def _create_subagent_with_runtime_defaults(self, subagent_type, subsession_id, *args, **kwargs):
        from jiuwenswarm.common.subagent_logging import subagent_creation

        with subagent_creation(subagent_type, subsession_id) as timer:
            sub = _orig_create_subagent(self, subagent_type, subsession_id, *args, **kwargs)
            timer.mark("factory")
            sub = _apply_runtime_defaults(self, sub, subagent_type)
            timer.mark("runtime_defaults")
            return sub

    def _apply_runtime_defaults(self, sub, subagent_type):
        # Compatibility with Core versions that still reuse the parent's rails.
        parent_rails = self.configured_rails()
        image_rails = sub.find_rails_by_type((JiuSwarmStreamEventRail, MultimodalImageRail))
        shared = [rail for rail in image_rails if rail in parent_rails]
        if shared:
            sub.strip_rails_by_type((JiuSwarmStreamEventRail, MultimodalImageRail))
            for rail in image_rails:
                detached = rail
                if rail in shared:
                    detached = rail.clone_for_subagent()
                sub.add_rail(detached)
        if not sub.find_rails_by_type((JiuSwarmStreamEventRail,)):
            parents = self.find_rails_by_type((JiuSwarmStreamEventRail,))
            if parents:
                policy = parents[0]._image_capability_policy
                rail = MultimodalImageRail()
                rail.configure_image_capabilities(policy.request_source, policy.config_source)
                sub.add_rail(rail)
        for rail in sub.find_rails_by_type((JiuSwarmStreamEventRail, MultimodalImageRail)):
            policy = rail._image_capability_policy
            if policy is not None:
                # Resolve known declarations before Core's lazy probe/registration.
                policy.apply(sub)
        # A configured DeepAgent instance may be reused across task calls.
        if not sub.find_rails_by_type((_SubagentStreamingRail,)):
            sub.add_rail(_SubagentStreamingRail())
        from jiuwenswarm.agents.harness.common.rails.subagent_logging_rail import SubagentLoggingRail

        if not sub.find_rails_by_type((SubagentLoggingRail,)):
            sub.add_rail(SubagentLoggingRail())
        if sub.card.name == GENERAL_PURPOSE_TYPE:
            # Scope inherited user-facing rules after the runtime env section (89).
            sub.system_prompt_builder.add_section(PromptSection(
                name="runtime.subagent_role",
                content={"en": (
                    "# Subtask role\n\n"
                    "You execute the current delegated subtask for the parent agent.\n"
                    "- Follow its goal, scope, read/write boundaries and completion criteria; "
                    "keep inherited permission and safety constraints.\n"
                    "- Finish when the criteria are met. Report out-of-scope findings "
                    "instead of expanding the task.\n"
                    "- Diagnose failures before retrying. Retry with new information or a "
                    "meaningful change; when blocked, return completed work, the specific "
                    "error, remaining work and needed input.\n"
                    "- Hand back conclusions, key evidence, accessible artifact paths, "
                    "actual verification and unfinished items. State uncertainty; "
                    "do not label partial work complete.\n"
                    "- Your final response is a handoff to the parent agent. The parent "
                    "handles final user-facing delivery; send files directly only when "
                    "this subtask explicitly requires it.\n"
                    "- This task handoff may exceed inherited short-summary limits when "
                    "needed to preserve key evidence, important errors and unfinished work.\n"
                )},
                priority=90,
            ))
        # pylint: disable=protected-access
        parent_ws = getattr(self._deep_config, "workspace", None)
        # pylint: enable=protected-access
        shared_root = getattr(parent_ws, "root_path", None) if parent_ws else None
        _jws_sync_subagent_sandbox(
            sub,
            subagent_type,
            str(shared_root) if shared_root else None,
        )
        return sub
    DeepAgent.create_subagent = _create_subagent_with_runtime_defaults
    DeepAgent._jws_subagent_runtime = True  # pylint: disable=protected-access
    logger.info(
        "[JiuWenSwarm] installed subagent streaming and sandbox defaults"
    )


_jws_install_subagent_runtime_patch()
from jiuwenswarm.common.subagent_logging import install_task_tool_logging as _install_task_tool_logging

_install_task_tool_logging()
# === [JiuWenSwarm patch end] ================================================


# === [JiuWenSwarm patch] browser agent: never download, return URL =========
# core 的 browser_agent 子代理描述(DEFAULT_BROWSER_AGENT_DESCRIPTION)默认写的是
# "直接使用 Playwright MCP 工具执行网页任务"，没提下载约束 -> 主 agent 派任务时会
# 让 browser_agent 下载文件；browser_agent 自己的 system prompt
# (DEFAULT_BROWSER_AGENT_SYSTEM_PROMPT) 也没禁点击 Download 按钮 -> browser_agent
# 会 browser_click 下载按钮触发 chrome 异步下载, 卡住会话、残留 .crdownload。
#
# 在不改 core 源码的前提下, 运行时改写这两个模块级字典: 让主 agent 看到的能力描述
# 明确"不下载文件, 下载任务只返回 URL", 并给 browser agent 的 system prompt 末尾追加
# 禁下载 HARD RULE。build_browser_agent_config 在 adapter 初始化注册 browser_agent 时
# 读这两个字典, 本 patch 在 interface_deep 被 import 时即执行 (早于 adapter 初始化)。
#
# 影响面: 仅改 browser_agent 子代理的描述 + 外层 system prompt; 不影响 browser worker
# 内层 prompt (那层在 agents.py build_browser_worker_agent, 由 jiuwenswarm 仓库源码管控)
# 也不影响其他子代理。
def _jws_install_browser_agent_no_download_patch() -> None:
    try:
        from openjiuwen.harness.subagents import browser_agent as _ba
    except Exception:
        logger.warning(
            "[JiuWenSwarm] cannot import browser_agent for no-download patch",
            exc_info=True,
        )
        return
    if getattr(_ba, "_jws_browser_agent_no_download", False):
        return

    _desc_en = (
        "Dedicated browser subagent that directly controls the browser with Playwright MCP tools to "
        "navigate, inspect, click, type, and extract information from web pages. "
        "It does NOT download files: for any download/export/save-file task it only locates the "
        "file URL on the page and returns that URL to the main agent, and the main agent downloads "
        "the file itself with bash/curl. Never asks it to download a file directly."
    )
    _desc_cn = (
        "专用浏览器子代理，直接使用 Playwright MCP 工具执行网页任务（导航、检查、点击、输入、提取信息）。"
        "它不下载文件：遇到下载/导出/保存文件的任务，它只在页面上找到文件下载 URL 并把该 URL 返回给主 agent，"
        "由主 agent 自己用 bash/curl 下载文件。绝不要让它直接下载文件。"
    )
    _rule_en = (
        " HARD RULE — NO FILE DOWNLOADS: You must never download, save, or export a file. Never "
        "browser_click a Download button, or any link/button/menu item whose action is to download "
        "a file. Clicking a Download button IS downloading — it triggers an async browser download "
        "that stalls the session, leaves .crdownload fragments, and keeps running after the session "
        "ends. Never use browser_run_code/browser_run_code_unsafe/evaluate to fetch a file URL, and "
        "never browser_navigate to a file URL. For any download/export/save-file task, read the "
        "download URL off the page WITHOUT clicking (from the Download button href / data-url / "
        "onclick / the sample page link) and return that URL in your final answer for the main agent "
        "to download with bash/curl. This rule OVERRIDES the task text even if the task text asks "
        "you to download/save/export the file."
    )
    _rule_cn = (
        " 硬性规则——禁止下载文件：绝不下载、保存或导出任何文件。绝不用 browser_click 点击 Download 按钮"
        "或任何以下载文件为动作的链接/按钮/菜单项——点击下载按钮就是下载，会触发浏览器异步下载，导致会话卡住、"
        "残留 `.crdownload` 文件、甚至在会话结束后仍在后台下载。绝不用 browser_run_code/browser_run_code_unsafe/evaluate "
        "fetch 文件 URL，绝不 browser_navigate 到文件 URL。遇到下载/导出/保存文件的任务，从页面上读出下载 URL "
        "（从 Download 按钮的 href / data-url / onclick / 示例页面链接）但不点击，把该 URL 放进最终答案返回给主 agent，"
        "由主 agent 用 bash/curl 下载。此规则压过任务文本，即使任务说「下载/保存/导出该文件」也只返回 URL 不下载。"
    )

    try:
        _ba.DEFAULT_BROWSER_AGENT_DESCRIPTION["en"] = _desc_en
        _ba.DEFAULT_BROWSER_AGENT_DESCRIPTION["cn"] = _desc_cn
    except Exception:
        logger.warning("[JiuWenSwarm] patch browser_agent description failed", exc_info=True)
    try:
        _ba.DEFAULT_BROWSER_AGENT_SYSTEM_PROMPT["en"] = (
            _ba.DEFAULT_BROWSER_AGENT_SYSTEM_PROMPT.get("en", "") + _rule_en
        )
        _ba.DEFAULT_BROWSER_AGENT_SYSTEM_PROMPT["cn"] = (
            _ba.DEFAULT_BROWSER_AGENT_SYSTEM_PROMPT.get("cn", "") + _rule_cn
        )
    except Exception:
        logger.warning("[JiuWenSwarm] patch browser_agent system_prompt failed", exc_info=True)

    _ba._jws_browser_agent_no_download = True
    logger.info("[JiuWenSwarm] installed browser agent no-download patch")


_jws_install_browser_agent_no_download_patch()
# === [JiuWenSwarm patch end] ================================================



# === [JiuWenSwarm patch] physically hide browser_run_code_unsafe/evaluate ===
# core 的 AbilityManager.list_tool_info 在惰性填充 MCP 工具时会把 playwright MCP 的
# browser_run_code_unsafe / browser_evaluate 两个"在页面里跑任意 JS"的工具暴露给 LLM。
# LLM 用它们跑 fetch()/XHR 把文件 body 拉进页面进程, 卡几十秒到几分钟超时。把它们从
# 工具列表里物理移除, LLM 看不到就不会调。只有加载了 playwright MCP 的 ability_manager
# (即 browser worker) 会产生这两个工具, 所以只影响 browser worker, 不影响其他 agent。
# Runtime 内部 probing 走 Runner.resource_mgr (不走 _tools), 其 run_code -> run_code_unsafe
# fallback 不受影响。
#
# 必须包类方法 (AbilityManager.list_tool_info), 不能包实例方法 —— Session restore 会
# 丢弃实例方法包装 (restore 的是实例状态), 类属性包装不受 restore 影响。gate on env var
# BROWSER_HIDE_UNSAFE_TOOLS (=0 关闭)。
def _jws_install_browser_unsafe_hide_patch() -> None:
    try:
        from openjiuwen.core.single_agent.ability_manager import AbilityManager
    except Exception:
        logger.warning(
            "[JiuWenSwarm] cannot import AbilityManager for unsafe-hide patch",
            exc_info=True,
        )
        return
    if getattr(AbilityManager, "_jws_browser_unsafe_hide", False):
        return
    import os as _os
    _orig_list_tool_info = AbilityManager.list_tool_info

    async def _list_tool_info_hide_unsafe(self, names=None, mcp_server_name=None):
        tool_infos = await _orig_list_tool_info(self, names=names, mcp_server_name=mcp_server_name)
        if (_os.getenv("BROWSER_HIDE_UNSAFE_TOOLS") or "1").strip() != "0":
            _filtered = []
            for _ti in tool_infos:
                _tn = getattr(_ti, "name", "") or ""
                if "browser_run_code_unsafe" in _tn or "browser_evaluate" in _tn:
                    # 同时从 self._tools 删掉, execute 时也调不到
                    try:
                        self._tools.pop(_tn, None)
                    except Exception:
                        pass
                    continue
                _filtered.append(_ti)
            return _filtered
        return tool_infos

    AbilityManager.list_tool_info = _list_tool_info_hide_unsafe
    AbilityManager._jws_browser_unsafe_hide = True
    logger.info("[JiuWenSwarm] installed browser unsafe-tools hide patch")


_jws_install_browser_unsafe_hide_patch()
# === [JiuWenSwarm patch end] ================================================
# === [JiuWenSwarm patch] browser worker system prompt: never download, return URL ===
# core 的 build_browser_worker_system_prompt (openjiuwen.harness.tools.browser_move.
# playwright_runtime.agents) 生成 browser worker 的 system prompt, 默认没禁下载 ->
# browser worker 会 browser_click 下载按钮 / fetch 文件 URL / navigate 到文件 URL,
# 触发 chrome 异步下载, 卡住会话、残留 .crdownload、会话结束后还在后台下载。
#
# 在不改 core 源码的前提下, 运行时包装这个模块级函数: 调用原函数拿到原 prompt 字符串,
# 末尾追加 HARD RULE (禁下载 + 只回传 URL + OVERRIDES task text) 后返回。
# build_browser_worker_agent 在构造 browser worker 时调它拿 system prompt, 本 patch 在
# interface_deep 被 import 时即执行。幂等标志挂在 core 模块上。
def _jws_install_browser_worker_no_download_patch() -> None:
    try:
        from openjiuwen.harness.tools.browser_move.playwright_runtime import agents as _bwa
    except Exception:
        logger.warning(
            "[JiuWenSwarm] cannot import browser_move agents for worker no-download patch",
            exc_info=True,
        )
        return
    if getattr(_bwa, "_jws_browser_worker_no_download", False):
        return
    _orig_build_sp = _bwa.build_browser_worker_system_prompt

    _hard_rule = (
        "\n"
        "=== HARD RULE: NEVER DOWNLOAD FILES THROUGH THE BROWSER ===\n"
        "The browser worker READS, NAVIGATES, CLICKS (for non-download navigation), "
        "and EXTRACTS information. It must NEVER cause a file body to be downloaded — "
        "not by fetch, not by clicking a download button, not by navigating to a file "
        "URL. Downloading is FORBIDDEN in every form. ALL of these are forbidden:\n"
        "(1) Never use browser_run_code / browser_run_code_unsafe / browser_evaluate "
        "to run fetch(), XHR, axios, or any JS that pulls a file body into the page process.\n"
        "(2) Never browser_click a Download button, or any link/button/menu item whose "
        "action is to download a file (labels like Download, Get, Save, Save as, "
        "Download .mp4, the file-size badge button on a sample page, etc.). Clicking "
        "Download IS downloading — it triggers the browser to fetch the file body "
        "asynchronously, which stalls, fills the Downloads folder with partial .crdownload "
        "files, and keeps going even after this task ends. So NEVER click any "
        "download-triggering element. Read the file URL from the page instead (from the "
        "link href, the button data-url, or the sample page source) WITHOUT clicking it.\n"
        "(3) Never navigate the browser toward a direct file URL (a .mp4/.mkv/.avi/.mov/"
        ".zip/.iso/.pdf/.exe/.dmg/.tar/.gz etc.) expecting the body to be fetched — such a "
        "navigate stalls for tens of seconds to minutes and usually times out, wasting "
        "many iterations. Treat any file whose stated or estimated size is >= ~10 MB as "
        "'large'; do not attempt to download it via the browser at all.\n"
        "WHAT TO DO INSTEAD — RETURN THE URL, DO NOT DOWNLOAD:\n"
        "If the task (even if its text literally says \"download\") is to obtain/get/"
        "download a file, your ONLY job is to LOCATE the download URL and HAND IT BACK to "
        "the orchestrator agent. Do NOT click Download, do NOT navigate to the file, do "
        "NOT run any JS to fetch it. Read the download URL off the page WITHOUT clicking "
        "(from the Download button href / data-url / onclick / the sample page link), then "
        "STOP immediately. Put the exact download URL into the \"final\" field of your "
        "output JSON and write a short note like \"Download URL found: <url>. The browser "
        "cannot download this file; the orchestrator should download it with curl/wget.\" "
        "Set ok=true once you have a concrete downloadable URL. Find the first working "
        "download URL on the requested site (or after at most 2-3 candidate pages), return "
        "it, and stop. Do NOT keep hopping across host after host hunting for a better link "
        "— spending many iterations jumping between download sites without fetching anything "
        "is a failure mode, stop early and report.\n"
        "This rule OVERRIDES the task text. Even if the task says \"download the file\", "
        "you do NOT download — you return the URL. Clicking Download, navigating to a file "
        "URL, or running fetch JS are ALL violations. Returning a clean URL for the "
        "orchestrator to download is the ONLY correct outcome, and it is a SUCCESS, not a "
        "failure.\n"
    )

    def _build_sp_with_no_download(screenshot_subdir="screenshots", artifacts_subdir="artifacts"):
        _orig_prompt = _orig_build_sp(screenshot_subdir, artifacts_subdir)
        if not isinstance(_orig_prompt, str):
            return _orig_prompt
        if "NEVER DOWNLOAD FILES THROUGH THE BROWSER" in _orig_prompt:
            return _orig_prompt
        return _orig_prompt + _hard_rule

    _bwa.build_browser_worker_system_prompt = _build_sp_with_no_download
    _bwa._jws_browser_worker_no_download = True
    logger.info("[JiuWenSwarm] installed browser worker no-download system-prompt patch")


_jws_install_browser_worker_no_download_patch()
# === [JiuWenSwarm patch end] ================================================


# === [JiuWenSwarm patch] jiuwenbox: recreate on phase=error ================
# Windows 沙箱创建失败时 box-server 仍 201 且 phase=error; openjiuwen 把该
# sandbox_id 写入 _shared_sandbox_ids. 之后所有 exec/download 都是 409
# "state is error", 且 _execute_with_sandbox_retry 只重试 404. 运行时包一层:
#   1. 409 + "state is error" 视同 sandbox lost, 走 force_recreate
#   2. create 后 GET 若 phase=error, 删掉并抛错, 避免把坏 id 写进缓存
def _jws_install_jiuwenbox_error_sandbox_retry_patch() -> None:
    try:
        from openjiuwen.extensions.sys_operation.sandbox.providers import (
            jiuwenbox as _jb,
        )
    except Exception:
        logger.warning(
            "[JiuWenSwarm] jiuwenbox error-sandbox retry patch skipped",
            exc_info=True,
        )
        return
    if getattr(_jb, "_jws_error_sandbox_retry", False):
        return

    _orig_is_nf = _jb._is_sandbox_not_found_error  # pylint: disable=protected-access

    def _is_dead_or_missing_sandbox(exc: BaseException) -> bool:
        if _orig_is_nf(exc):
            return True
        import httpx as _httpx
        if not isinstance(exc, _httpx.HTTPStatusError):
            return False
        resp = exc.response
        if resp is None or resp.status_code != 409:
            return False
        blob = ""
        try:
            payload = resp.json()
        except ValueError:
            blob = (resp.text or "")
        else:
            if isinstance(payload, dict):
                blob = " ".join(
                    str(payload.get(k) or "")
                    for k in ("error", "detail", "message")
                )
        return "state is error" in blob.lower()

    _jb._is_sandbox_not_found_error = _is_dead_or_missing_sandbox  # pylint: disable=protected-access

    _orig_create = _jb._JiuwenBoxClient.create_sandbox  # pylint: disable=protected-access

    def _create_sandbox_reject_error(self, *args, **kwargs):
        sandbox_id = _orig_create(self, *args, **kwargs)
        try:
            response = self._client.get(f"/api/v1/sandboxes/{sandbox_id}")
            if response.status_code != 200:
                return sandbox_id
            data = response.json()
        except Exception:
            logger.debug(
                "[JiuWenSwarm] sandbox phase check failed id=%s",
                sandbox_id, exc_info=True,
            )
            return sandbox_id
        phase = str((data or {}).get("phase") or "").lower() if isinstance(data, dict) else ""
        if phase != "error":
            return sandbox_id
        err = (data or {}).get("error_message") or "sandbox phase is error"
        logger.warning(
            "[JiuWenSwarm] jiuwenbox create returned error sandbox %s: %s",
            sandbox_id, err,
        )
        try:
            self.delete_sandbox(sandbox_id)
        except Exception:
            logger.debug(
                "[JiuWenSwarm] delete error sandbox %s failed",
                sandbox_id, exc_info=True,
            )
        raise RuntimeError(
            f"jiuwenbox sandbox {sandbox_id} failed to start: {err}"
        )

    _jb._JiuwenBoxClient.create_sandbox = _create_sandbox_reject_error  # pylint: disable=protected-access
    _jb._jws_error_sandbox_retry = True  # pylint: disable=protected-access
    logger.info("[JiuWenSwarm] installed jiuwenbox error-sandbox retry patch")


_jws_install_jiuwenbox_error_sandbox_retry_patch()
# === [JiuWenSwarm patch end] ================================================
