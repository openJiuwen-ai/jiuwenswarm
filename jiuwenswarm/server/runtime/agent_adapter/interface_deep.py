# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""JiuWenSwarm Deep Adapter - 基于 openjiuwen DeepAgent 的适配器实现.

此模块实现 AgentAdapter 协议，封装 Deep SDK 的所有专属逻辑。
公共编排逻辑（session 队列、Skills 路由、heartbeat 等）由 Facade 层处理。
"""

from __future__ import annotations

import asyncio
import copy
import hashlib
import importlib
import inspect
import json
import logging
import operator
import os
import platform
import re
import subprocess
import sys
import threading
import time
import uuid
import weakref
from collections import Counter
from contextlib import AbstractContextManager, aclosing, nullcontext
from contextvars import ContextVar, Token
from dataclasses import dataclass, field, replace
from pathlib import Path
from shutil import which
from typing import TYPE_CHECKING, Any, AsyncIterator, Callable, ClassVar, List, Optional, Tuple, cast

import yaml
from openjiuwen.core.context_engine.schema.config import CompressionRecallConfig, ContextEngineConfig
from openjiuwen.core.foundation.kv_cache import KVCacheAffinityConfig
from openjiuwen.core.foundation.llm import ModelRequestConfig, ModelClientConfig, Model
from openjiuwen.core.foundation.llm.utils.provider_utils import is_openai_account_provider
from openjiuwen.core.foundation.store.base_embedding import EmbeddingConfig
from openjiuwen.core.foundation.tool import ToolCard, McpServerConfig
from openjiuwen.core.common.logging import server_logger
from openjiuwen.core.runner import Runner
from openjiuwen.core.session.checkpointer import CheckpointerFactory
from openjiuwen.core.single_agent import AgentCard, ReActAgentConfig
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
from openjiuwen.harness.factory import (
    _inject_general_purpose_subagent,
    create_deep_agent,
)
from openjiuwen.harness.prompts import resolve_language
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
from openjiuwen.harness.rails.personal_context import PersonalContextRail
# personal_context.im 子模块仅较新 openjiuwen 提供；缺失时降级（不挂载 im_search 工具），
# 与下方 PersonalContextRail 的可选语义、以及本文件 TTSEConfig 的降级写法保持一致。
try:
    from openjiuwen.harness.personal_context.im.search_tool import ImSearchTool
    from openjiuwen.harness.personal_context.im.sqlite_search import SqliteImSearchStore
except ImportError:
    ImSearchTool = None  # type: ignore[misc, assignment]
    SqliteImSearchStore = None  # type: ignore[misc, assignment]
from openjiuwen.harness.rails.evolution import EvolutionReviewRuntime
try:
    from openjiuwen.harness.rails.evolution import (
        TTSEConfig,
        TTSERail,
    )
except ImportError:
    TTSEConfig = None  # type: ignore[misc, assignment]
    TTSERail = None  # type: ignore[misc, assignment]
from openjiuwen.harness.rails.context_engineer.context_assemble_rail import ContextAssembleRail
from openjiuwen.harness.rails.context_engineer.context_processor_rail import ContextProcessorRail
# FullCompact 仅用于溢出兜底（413/上下文溢出），日常压缩由 preset 链承担。
# 从 processor.compressor 包入口取 Config（__init__ 显式导出，跨版本稳定）；
# _merge_processors 只认 BaseModel 实例，不区分配置类来源
from openjiuwen.core.context_engine.processor.compressor import FullCompactProcessorConfig
from openjiuwen.harness.rails.interrupt.confirm_rail import ConfirmPayload as _SkillTurboConfirmPayload
try:
    from openjiuwen.agent_evolving.skill_self_evolution import resolve_skill_evolution_action
except ImportError:
    def resolve_skill_evolution_action(  # type: ignore[misc]
        skill_name: str,
        *,
        default_auto_save: bool = True,
        **_kwargs: Any,
    ) -> str:
        """Fallback when agent-core lacks skill_self_evolution."""
        return "auto" if default_auto_save else "suggest"
from openjiuwen.harness.subagents.browser_agent import build_browser_agent_config
from openjiuwen.harness.subagents.research_agent import build_research_agent_config
from openjiuwen.harness.tools import (
    create_audio_tools,
    create_vision_tools,
)
from openjiuwen.harness.goal.schema import GoalOperationError, GoalStatus
from openjiuwen.harness.schema.interaction import (
    InteractionEventType,
    InputDispatchMode,
    SendInputRequest,
)
from openjiuwen.harness.schema.task import TodoStatus
from openjiuwen.harness.tools.todo_store import TodoSnapshot
from openjiuwen.harness.workspace.workspace import Workspace, WorkspaceNode
from jiuwenswarm.agents.harness.common.browser_defaults import (
    DEFAULT_BROWSER_AGENT_MAX_ITERATIONS,
)
from jiuwenswarm.server.runtime.agent_adapter.statusline_setup_agent import (
    DEFAULT_STATUSLINE_SETUP_MAX_ITERATIONS,
    STATUSLINE_SETUP_AGENT_TYPE,
    build_statusline_setup_agent_config,
)
from jiuwenswarm.server.runtime.agent_adapter.refusal_text_scrub import (
    RefusalTextScrub,
    is_refusal_scrub_control,
)
from jiuwenswarm.server.runtime.agent_adapter.todo_close_text_hold import (
    TodoCloseTextHold,
    is_todo_close_control,
)

from jiuwenswarm.agents.harness.common.tools.deepresearch import (
    get_deepresearch_tools,
    push_deepresearch_route,
    reset_deepresearch_route,
)
from jiuwenswarm.agents.harness.common.tools.deepresearch.deepresearch_rewrite_fast_path import (
    RewriteFastPathResult,
    run_rewrite_fast_path,
)
from jiuwenswarm.agents.harness.common.tools.deepresearch.deepresearch_rewrite_html_followup import (
    PENDING_HTML_EXPORT_STATE_KEY,
    RewriteHtmlFollowupResult,
    RewriteHtmlTarget,
    decode_html_tool_result,
    is_html_followup_request,
    target_from_commit_result,
    target_from_state,
)
from jiuwenswarm.server.runtime.agent_adapter.deep.pure_helpers import (
    _account_deepresearch_sdk_usage,
    _accumulate_usage,
    _acp_runtime_tools_enabled,
    _append_cancelled_tools_to_history,
    _apply_reasoning_only_empty_reply_fallback,
    _approved_plan_exit_resume_tool_call_id,
    _circuit_breaker_config_from_mapping,
    _coerce_circuit_breaker_threshold,
    _cron_execution_checkpointer,
    _cron_session_has_context,
    _deepresearch_rewrite_publish_uncertain,
    _deepresearch_rewrite_replay_conflict,
    _deepresearch_rewrite_terminal_kind,
    _deepresearch_usage_summary,
    _enterprise_resource_id_from_request,
    _extract_deepresearch_sdk_usage,
    _extract_followup_prompt,
    _extract_request_interactive_ask,
    _extract_request_system_prompt,
    _extract_usage_metadata,
    _followup_response,
    _format_approval_summary,
    _format_goal_control_message,
    _format_llm_usage_summary,
    _generated_metric_id_key,
    _get_a2x_config,
    _get_active_package_config_paths,
    _get_registered_sys_operation_by_isolation_key,
    _goal_completed_history_exists,
    _goal_record_payload,
    _has_uploaded_file,
    _inject_attribution_to_config,
    _inject_request_id_into_inputs,
    _interaction_goal_updated_payload,
    _is_approval_event,
    _is_eternal_interaction_resume,
    _is_interrupt_resume_dispatch,
    _is_interrupt_skill_evolution_approval_params,
    _is_regular_skill_evolution_approval_params,
    _is_related_session,
    _is_subagent_approval_answer,
    _leftover_request_mcp_servers,
    _new_usage_accumulator,
    _normalize_deepresearch_usage,
    _normalize_reload_value,
    _parse_goal_slash_intent,
    _push_auto_rebuild_published_metric,
    _push_skill_sleep_published,
    _push_skill_sleep_suggest,
    _push_team_skill_evolve_resolution_status,
    _record_goal_set_history_if_needed,
    _schedule_goal_completed_history_if_needed,
    _reset_deepresearch_route_context,
    _reset_runtime_cron_context,
    _resolve_enable_task_loop,
    _resolve_eternal_conversation_enabled,
    _resolve_headless_from_config,
    _resolve_input_dispatch_mode,
    _resolve_interrupt_session_id,
    _resolve_managed_browser_binary_from_config,
    _resolve_skill_sleep_traces_dir,
    _resolve_subagent_approval_answer,
    resolve_subagent_approval_source,
    _restore_omitted_reload_fields,
    _run_cleanup_steps,
    _select_registered_runtime_tool_names,
    _loop_running_elsewhere,
    _is_cross_loop_error,
    _session_adapter_key,
    _session_adapter_lock_has_waiters,
    _session_has_live_subagent_runtime,
    _should_fill_reasoning_only_empty_final,
    _should_parse_tui_goal_slash,
    _skill_turbo_answers_to_confirm_payload,
    _strip_skill_md_fence,
    _structured_goal_op_from_request,
    _resolved_sys_operation_isolation_key,
    _sys_operation_isolation_key,
    _ttse_consult_knobs,
    _valid_deepresearch_rewrite_request_id,
    _wants_attach_goal,
)
from jiuwenswarm.server.runtime.agent_adapter.deep.model_factory import (
    _build_audio_model_config,
    _build_image_gen_model_config,
    _build_image_tool_fallback_notice,
    _build_messages_for_model,
    _build_model_from_entry,
    _build_multimodal_image_rail,
    _build_video_model_config,
    _build_vision_model_config,
    _embedding_config_fingerprint,
    _inject_model_routing_into_inputs,
    _inject_model_selection_into_inputs,
    _mask_model_secret,
    _mcc_looks_usable,
    _model_looks_usable,
    _model_reload_fingerprint,
    _models_config_fingerprint,
    _prepare_multimodal_image_inputs,
    _resolve_enable_read_image_multimodal,
    _stable_reload_fingerprint,
    _system_prompt_reload_fingerprint,
    parse_int,
    refresh_model_credential_snapshot,
)
from jiuwenswarm.server.runtime.agent_adapter.deep.stream_parse import (
    _apply_hitl_suppress_clear,
    _approval_chunk_from_event,
    _drain_final_content_to_deltas,
    _fast_path_chunks,
    _is_ask_user_payload,
    _is_hitl_suppress_noise_chunk,
    _iter_delta_for_unstreamed_final,
    _parse_stream_chunk,
    _propagate_stream_source_id,
    _rewrite_html_followup_chunks,
    _rewrite_skill_turbo_usage_chunk,
    _run_failure,
    _stream_text_payload,
)
from jiuwenswarm.server.runtime.agent_adapter.deep.checkpoint_db import (
    CheckpointMigrationError,
    _build_mysql_async_engine,
    _build_postgresql_async_engine,
    _gateway_db_pool_kwargs,
    attach_enterprise_db_client_if_needed,
    build_checkpointer_conf,
    create_or_reuse_checkpointer,
    ensure_persistent_checkpointer,
    format_checkpointer_log_target,
    get_configured_checkpoint_type,
    reset_shared_checkpoint_for_tests,
    tenant_checkpoint_location,
)
from jiuwenswarm.server.runtime.agent_adapter.deep.parse_utils import (
    _clean_heartbeat_content,
    _env_truthy,
    _parse_bool,
)
from jiuwenswarm.server.runtime.agent_adapter.deep.stage_log import (
    _SLOW_RAIL_BUILD_MS,
    _SLOW_RUNTIME_CONFIG_MS,
    _STAGE_LOG_THRESHOLD_ENV,
    _stage_breakdown_logger,
)
from jiuwenswarm.server.runtime.agent_adapter.deep.git_facts import (
    _STABLE_GIT_FACTS,
    _STABLE_GIT_FACTS_LOCK,
    _STABLE_GIT_FACTS_MAX,
    _StableGitFacts,
    _read_git_head,
    _resolve_stable_git_facts,
)
from jiuwenswarm.server.runtime.agent_adapter.deep.deepresearch_request import (
    _DEEPRESEARCH_FOLLOWUP_ACTIONS,
    _DEEPRESEARCH_REPORT_TYPES,
    _INVALID_DEEPRESEARCH_REPORT_TYPE_MESSAGE,
    _extract_deepresearch_followup,
    _extract_requested_report_type,
)
from jiuwenswarm.server.runtime.agent_adapter.deep.progressive_tools import (
    _DEFAULT_PROGRESSIVE_EAGER_TOOLS,
    _LEGACY_PROGRESSIVE_EAGER_TOOL_ALIASES,
    _PROGRESSIVE_META_TOOL_NAMES,
    _TTSE_CONSULT_TOOL_NAME,
    _ensure_progressive_meta_tools,
    _ensure_ttse_consult_eager_tool,
    _merge_ttse_config,
    _normalize_progressive_eager_tools,
    _normalize_tool_names,
    _ttse_consult_should_be_eager,
    build_progressive_tool_rail_from_config,
    is_subagent_tool_lazy_load_enabled,
)
from jiuwenswarm.server.runtime.agent_adapter.deep.stream_source import (
    STREAM_SOURCE_ID_FIELD,
    _SKILL_TURBO_TOOL_ID_SUFFIX,
    _ask_user_questions_key,
    _is_foreign_stream_source,
    _is_outer_react_tool_result,
    _tool_result_lookup,
)
from jiuwenswarm.server.runtime.agent_adapter.deep.observability_helpers import (
    _extract_iteration_from_chunk,
    _extract_iteration_from_obj,
    _resolve_observability_mode,
)
from jiuwenswarm.server.runtime.agent_adapter.deep.agent_config_helpers import (
    _SESSION_ADAPTER_IDLE_TTL_ENV,
    _SKILL_SESSION_LAZY_REFRESH_ENV,
    _agent_ras_kwargs_from_config,
    _deep_agent_context_engine_config,
    _deep_agent_kv_cache_affinity_config,
    _model_provider,
    _model_routing_enabled,
    _optional_enable_subagent_runtime,
    _resolve_instance_config_base,
    _session_adapter_idle_ttl_default,
    _set_skill_evolution_triggers,
    _skill_session_lazy_refresh_enabled,
    _try_add_cache_control,
    init_permission_engine,
)
from jiuwenswarm.server.runtime.agent_adapter.deep.subagent_load import (
    _agent_def_to_subagent_config,
    _load_custom_subagents,
)
from jiuwenswarm.server.runtime.agent_adapter.deep.context_assembly import (
    _build_context_assemble_rail,
    _build_context_processor_rail,
    _resolve_session_memory_config,
    _sync_context_assemble_tool_allowlist,
)
from jiuwenswarm.server.runtime.agent_adapter.deep.llm_io_trace_patch import (
    _LATENCY_PRE_LLM_MARKED,
    _LLM_IO_TRACE_PATCH_APPLIED,
    _LLM_TRACE_ITERATION,
    _LLM_TRACE_MODEL_NAME,
    _LLM_TRACE_REQUEST_ID,
    _LLM_TRACE_SESSION_ID,
    _REASONING_TRACE_LOG_BATCH,
    _apply_llm_io_trace_patch,
    _log_latency_pre_llm_once,
)
from jiuwenswarm.server.runtime.agent_adapter.deep.runtime_tool_context import (
    _CRON_TOOL_BOUND,
    _CRON_TOOL_CHANNEL_ID,
    _CRON_TOOL_METADATA,
    _CRON_TOOL_MODE,
    _CRON_TOOL_NAMES,
    _CRON_TOOL_SESSION_ID,
    _DeepResearchRouteContextToken,
    _RUNTIME_TOOL_A2A_POLICY_ID,
    _RUNTIME_TOOL_RESOURCE_ID,
    _RuntimeCronContextTokens,
    _RuntimeCronToolContext,
    get_runtime_tool_a2a_policy_id,
    get_runtime_tool_channel_id,
    get_runtime_tool_metadata,
    get_runtime_tool_resource_id,
    get_runtime_tool_session_id,
)
from jiuwenswarm.server.runtime.agent_adapter.deep.adapter_types import (
    _ACP_BLOCKED_DEFAULT_TOOL_NAMES,
    _DEEPRESEARCH_CHECKPOINT_UNCERTAIN,
    _DEEPRESEARCH_CHECKPOINT_UNCERTAIN_MESSAGE,
    _DEEPRESEARCH_REWRITE_DELIVERY_FAILURE_MESSAGE,
    _DEEPRESEARCH_REWRITE_PUBLISH_UNCERTAIN_MESSAGE,
    _DEEPRESEARCH_REWRITE_REPLAY_MAX_BYTES,
    _DEEPRESEARCH_REWRITE_REPLAY_MAX_ENTRIES,
    _DEEPRESEARCH_REWRITE_REPLAY_PATH_MAX_BYTES,
    _DEEPRESEARCH_REWRITE_REQUEST_ID_MAX_LENGTH,
    _DEEPRESEARCH_REWRITE_REPLAY_SCHEMA_VERSION,
    _DEEPRESEARCH_REWRITE_REPLAY_STATE_KEY,
    _DEEPRESEARCH_REWRITE_REPLAY_TERMINAL_KINDS,
    _DEEPRESEARCH_REWRITE_SUCCESS_MESSAGE,
    _GitSnapshot,
    _MISSING_SESSION_MEMORY_MGR,
    _MODE_DISPLAY_MAP,
    _RailBuildInfo,
    _RequestMcpToolBuffers,
    _SKILL_RETRIEVAL_TOOL_NAMES,
    OfficeClawMcpBuiltinNameConflict,
)
from jiuwenswarm.server.runtime.agent_adapter.deep.adapter_statics import (
    _browser_runtime_enabled,
    _build_context_overflow_recovery_rail,
    _build_disabled_tools_rail,
    _build_eternal_conversation_rail,
    _build_mcp_server_config,
    _build_model_routing,
    _build_request_summary_rail,
    _build_response_prompt_rail,
    _build_security_rail,
    _build_stream_event_rail,
    _extract_enabled_mcp_server_entries,
    _is_acp_tool_profile,
    _is_subagent_default_enabled,
    _is_subagent_enabled,
    _register_agent_owned_tool,
    _register_shared_tool,
    _resolve_enable_subagent_runtime,
    _resolve_prompt_channel,
    _sync_browser_runtime_environment,
    shutdown_context_session_memory,
    supports_pending_reload,
)
from jiuwenswarm.server.runtime.agent_adapter.deep.rail_factory import (
    _build_avatar_rail,
    _build_extension_config_debug_rail,
    _build_heartbeat_rail,
    _build_llm_retry_rail,
    _build_skill_protocol_prompt_rail,
    _build_remote_skill_read_only_prompt_rail,
    _build_task_execution_rail,
    _build_work_plan_approval_rail,
    _is_sandbox_bound_rail,
    _load_extra_rails_from_env,
    _load_extra_tools_from_env,
    _office_claw_thread_id_from_tools,
    _set_rail_sys_operation,
    _should_register_acp_runtime_tools,
    _stage_request_mcp_tools,
    _suspend_subagent_permission_rails,
    find_team_skill_rail,
)

if TYPE_CHECKING:
    from openjiuwen.harness.schema.config import SubAgentConfig
    from jiuwenswarm.server.runtime.agent_adapter.steering import SteeringSession
    from jiuwenswarm.server.runtime.agent_config_service import AgentDefinition

GOAL_UPDATED_EVENT_TYPE = InteractionEventType.GOAL_UPDATED.value
_ERROR_EVENT = getattr(InteractionEventType, "EXECUTION_ERROR", None)
if _ERROR_EVENT is None:
    _ERROR_EVENT = getattr(InteractionEventType, "RUNTIME_ERROR")
ERROR_EVENT_TYPE = _ERROR_EVENT.value
_INTERRUPT_OUTPUT_ATTACH_RETRY_COUNT = 20
_INTERRUPT_OUTPUT_ATTACH_RETRY_INTERVAL_SECONDS = 0.05

# 回合终态出站帧：TurnFinalizerRail 的 turn.complete 在 answer 帧之前到达，
# 流循环先暂存，排到这些帧之后再转发（正常回合 chat.final；失败回合
# chat.error / execution.error）。S3 契约 §5.2 / §11.1 J12。
_TURN_TERMINAL_EVENT_TYPES = frozenset({"chat.final", "chat.error", ERROR_EVENT_TYPE})

# ⑨-2 错误终态停流的 turn.complete 排空窗口：TurnFinalizerRail 的钩子帧在
# 本轮收尾写入，紧跟错误终态帧（毫秒级）；复活续轮的新 chunk 要等下一轮
# LLM 调用（秒级，含首 token 延迟）。窗口取两者之间——超时即放弃钩子帧，
# 直接走 abort 关流，锁释放路径（B_17）不受影响。
_ERROR_TERMINAL_TURN_COMPLETE_DRAIN_SECONDS = 1.0


def _is_request_terminal_error_frame(parsed: Any, raw_payload: Any = None) -> bool:
    """True when a parsed frame is a request-level terminal error that must stop the stream consumer.

    口径与 B_13 error 终态出站守卫一致：``chat.error`` / ``execution.error`` 均为
    本轮请求级终态（前端 useWebSocket 收到即清 activeRequestIdRef，skill_turbo
    侧刻意绕开 chat.error 发 plan.finished 也锚定同一契约）。错误帧出站后消费
    循环不得继续等待 run 自然结束——软停恢复耗尽等路径在错误帧后仍会续跑占锁
    。子流镜像帧（stream_source_id 非 main）属于子会话的
    终态而非父轮终态，不在此列；HITL 卡在飞的豁免由调用方按轮次状态判定。

    ``raw_payload`` 是原始 chunk payload：解析层错误分支（build_chat_error_event）
    不透传 stream_source_id，来源标记只存在于原始 payload 上，豁免判定必须
    优先查它；parsed 自身的标记作为无原始 payload 时的兜底。
    """
    if not isinstance(parsed, dict):
        return False
    if parsed.get("event_type") not in ("chat.error", ERROR_EVENT_TYPE):
        return False
    if _is_foreign_stream_source(raw_payload) or _is_foreign_stream_source(parsed):
        return False
    return True


# 协议化恢复信号（agent-core RESUME_SIGNAL，react_agent invoke resume 分支发出）：
# 显式标记"runner 已进入恢复执行"，消费端据此精确清除 HITL suppress，取代
# "首个非噪声 chunk"启发式。用字面量而非 import：隔离 venv openjiuwen 版本差异。
# 信号本身无用户可见内容，_parse_stream_chunk 对未知类型返回 None 将其吞掉。
_RESUME_SIGNAL_CHUNK_TYPE = "__resume_signal__"


from jiuwenswarm.agents.harness.team.a2x.a2x_registry_runtime import (
    init_a2x_client,
    register_blank_agent_if_teammate,
    resolve_a2x_config,
)
from jiuwenswarm.agents.harness.common.tools.cron.cron_runtime import CronRuntimeBridge
from jiuwenswarm.server.runtime.agent_adapter.llm_io_trace import (
    begin_llm_trace_event,
    end_llm_trace_event,
    log_invoke_input,
    log_invoke_output,
    log_reasoning_delta,
    log_stream_input,
    log_stream_output,
)
from jiuwenswarm.agents.harness.common.auto_harness import AutoHarnessService
from jiuwenswarm.agents.harness.common.rails.interrupt.interrupt_helpers import (
    INTERRUPT_RESUME_SOURCES,
    SKILL_EVOLUTION_APPROVAL_SCHEMA,
    PermissionRailBuildOptions,
    build_permission_rail,
    convert_interactions_to_ask_user_question,
    strip_hitl_seq_suffix,
)
from jiuwenswarm.agents.harness.common.tools.todo_compat import (
    CompatibleTodoModifyTool,
    install_todo_modify_compat_patch,
)
from jiuwenswarm.common.openjiuwen_rail_compat import (
    call_attach_output,
    filter_unsupported_kwargs,
    install_evolution_rail_kwargs_compat,
)
from jiuwenswarm.agents.harness.common.prompt.prompt_builder import build_agent_identity_prompt
from jiuwenswarm.agents.harness.common.rails.llm_retry_notify_rail import NotifyingLLMRetryRail
from jiuwenswarm.agents.harness.common.rails.turn_finalizer_rail import (
    TURN_COMPLETE_STREAM_TYPE,
)
from jiuwenswarm.agents.harness.common.rails.execution_guard import (
    CircuitBreakerConfig,
    CircuitBreakerRail,
)
from jiuwenswarm.agents.harness.common.rails import (
    DeepResearchExecutionRail,
    JiuSwarmStreamEventRail,
    MultimodalImageRail,
    ResponsePromptRail,
    RuntimePromptRail,
    StructuredAskUserRail,
    SymphonyOrchestrationRail,
    TaskExecutionRail,
    ContextOverflowRecoveryRail,
)
from jiuwenswarm.agents.harness.common.rails.ask_user_templates import (
    ASK_USER_TEMPLATES,
)
from jiuwenswarm.agents.harness.common.rails.eternal_conversation import (
    EternalConversationRail,
)
from jiuwenswarm.agents.harness.common.rails.disabled_tools_rail import (
    DisabledToolsRail,
)
from jiuwenswarm.agents.harness.common.rails.skill_active_state import (
    SkillActiveStateRail,
    clear_session_skill_state,
    get_session_active_skill,
    resolve_stale_invoke_limit,
)
from jiuwenswarm.agents.harness.common.rails.skill_credential_injection_rail import (
    SkillCredentialInjectionRail,
    coalesce_config_skill_envs,
    coalesce_skill_envs,
)
from jiuwenswarm.agents.harness.common.rails.skill_sleep_rail import SkillSleepRail
from jiuwenswarm.agents.harness.common.skill_sleep import (
    SkillCallCounter,
    SkillSleepRunner,
    SleepModelSpec,
)
from jiuwenswarm.agents.harness.common.rails.concurrent_safe_rails import (
    ConcurrentSafeSysOperationRail,
    ConcurrentSafeTaskPlanningRail,
)
from jiuwenswarm.agents.harness.common.rails.turn_finalizer_rail import (
    TurnFinalizerRail,
    TurnTodoCompleter,
    TurnTodoLoader,
)
from jiuwenswarm.common.config import get_model_names
from jiuwenswarm.common.model_identity import (
    build_model_credential_fingerprint,
    build_model_identity_reference,
    normalize_model_identity_reference,
)
from jiuwenswarm.common.hooks_config import load_hooks_config
from jiuwenswarm.common.log_context import reset_log_session_id, set_log_session_id
from jiuwenswarm.common.log_preview import preview_text
from jiuwenswarm.common.mode_matrix import (
    canonicalize_mode_text,
    compose_web_mode,
    deprecate_mode,
    normalize_work_mode,
)
from jiuwenswarm.common.stage_timer import StageTimer
from jiuwenswarm.common.tool_ownership import mark_stateless, register_tool, unregister_tool
from jiuwenswarm.server.hooks.user_hook_rail import UserHookRail
from jiuwenswarm.server.sandbox.jiuwenbox_runner import JiuwenBoxRunner
from jiuwenswarm.agents.harness.common.rails.permissions.owner_scopes import (
    TOOL_PERMISSION_CONTEXT,
    setup_permission_context,
    cleanup_permission_context,
)
from jiuwenswarm.agents.harness.common.memory.config import (
    clear_config_cache,
    clear_embed_config_db_cache,
    clear_memory_config_db_cache,
    get_embed_config,
    get_memory_mode,
    is_memory_enabled,
    is_proactive_memory,
)
from jiuwenswarm.agents.harness.common.memory.external_memory_config import is_builtin_memory_allowed
from jiuwenswarm.common.model_config_validation import is_placeholder_api_base
from jiuwenswarm.agents.harness.common.rails.permissions.tool_permission_context import TOOL_PERMISSION_CHANNEL_ID
from jiuwenswarm.agents.harness.common.rails.permissions.config_loader import (
    get_base_permissions_config,
    get_effective_permissions_config,
    lookup_standard_permissions_agent_id,
    merge_session_permissions_overlay,
    reset_permissions_agent_base,
    reset_permissions_session_scope,
    resolve_permissions_body_from_enterprise,
    resolve_yaml_agent_permissions_body,
    setup_permissions_agent_base,
    setup_permissions_session_scope,
)
from jiuwenswarm.server.runtime.session.session_metadata import build_server_push_message
from jiuwenswarm.server.runtime.session.session_history import append_history_record, load_history_records
from jiuwenswarm.server.runtime.skill.skill_manager import SkillManager
from jiuwenswarm.server.runtime.agent_adapter.evolution_helpers import (
    EVOLUTION_ACCEPT_LABELS,
    AUTO_REBUILD_SOURCE_MANUAL,
    AUTO_REBUILD_SOURCE_WATCHER,
    EVOLUTION_EXECUTE_LABELS,
    AutoRebuildJob,
    EvolutionPushContext,
    auto_rebuild_job,
    REGULAR_EVOLUTION_SLASH_WARNING_PHRASES,
    TEAM_EVOLUTION_EVENT_TIMEOUT_SEC,
    TEAM_EVOLUTION_HIDDEN_TERMINAL_STAGES,
    TEAM_EVOLUTION_IDLE_SLEEP_SEC,
    TEAM_EVOLUTION_NOOP_STAGES,
    approve_evolution_records,
    answers_select_option,
    approved_record_ids_from_answers,
    build_evolution_status_update,
    event_payload_dict,
    evolution_meta_from_payload,
    evolution_outcome_from_event,
    evolution_meta_from_params,
    evolution_slash_command_name,
    evolution_slash_result,
    is_evolution_approval_event,
    is_evolution_outcome_event,
    merge_evolution_disabled_skills,
    push_evolution_event,
    push_evolution_generated,
    push_evolution_progress,
    push_evolution_published,
    push_evolution_status,
    record_ids_from_pending_approval,
    reject_evolution_records,
    resolve_evolution_event_timeout_sec,
    snapshot_auto_evolution_metric_items,
    sync_evolution_disabled_skills,
    team_evolution_terminal_progress,
    terminal_stage,
    visible_evolution_progress_from_events,
    visible_regular_evolution_start_progress,
)
from jiuwenswarm.server.runtime.agent_adapter.evolution_slash import (
    EvolutionSlashContext,
    handle_evolution_slash_command,
)
from jiuwenswarm.server.runtime.agent_adapter import evolution_version as evolution_version_ctl
from jiuwenswarm.server.runtime.agent_adapter.subagent_stream import (
    clear_subagent_progress_batch,
    try_handle_subagent_chunk,
)
from jiuwenswarm.server.utils.stream_utils import (
    build_chat_error_event,
    build_tool_result_payload,
    normalize_context_usage_payload,
    parse_ask_user_question_payload,
)
from jiuwenswarm.edition import is_enterprise
from jiuwenswarm.common.local_env_config import (
    bind_agent_env_ns,
    bind_task_env_overlay,
    build_effective_env_overlay,
    promote_staged_env,
    read_env,
    reset_agent_env_ns,
    reset_task_env_overlay,
)
from jiuwenswarm.server.runtime.reload_result import (
    ReloadResult,
    env_touches_shared_skills_dirs,
    env_touches_task_memory,
)
from jiuwenswarm.agents.harness.common.tools.multimodal_config import (
    apply_audio_model_config_from_yaml,
    apply_image_gen_model_config_from_yaml,
    apply_video_model_config_from_yaml,
    apply_vision_model_config_from_yaml,
    dedicated_multimodal_model_configured,
    complete_multimodal_model_configured,
    clear_multimodal_env_groups,
    MULTIMODAL_ENV_GROUP_KEYS,
    multimodal_env_anchor_present,
)
from jiuwenswarm.agents.harness.common.tools.task_tools import clear_task_memory_service
from jiuwenswarm.agents.harness.common.tools.video_tools import video_understanding
from jiuwenswarm.agents.harness.common.tools.image_tools import generate_image

from jiuwenswarm.agents.harness.common.tools import (
    SendFileToolkit,
    SkillRetrievalToolkit,
    SkillToolkit,
    is_skill_retrieval_enabled,
    SymphonyToolkit,
)
from jiuwenswarm.agents.harness.common.rails.skill_retrieval_prompt_rail import (
    SkillRetrievalPromptRail,
)
from jiuwenswarm.agents.harness.common.rails.progressive_tool_rail import (
    ProgressiveToolRail,
)
from jiuwenswarm.agents.harness.common.rails.a2a_outbound_toolkit_rail import (
    A2AOutboundToolkitRail,
)
from jiuwenswarm.symphony.config import load_symphony_config
from jiuwenswarm.agents.harness.common.tools.wiki_tools import wiki_ingest, wiki_query, wiki_lint
from jiuwenswarm.agents.harness.common.long_horizon.tools import (
    get_decorated_tools as get_long_horizon_tools,
)
from jiuwenswarm.agents.harness.common.tools.harness_named_web_tools import (
    build_jiuwen_harness_named_web_tools,
)
from jiuwenswarm.agents.harness.common.tools.acp_output_tools import get_tools as get_acp_output_tools
from jiuwenswarm.agents.harness.common.tools.acp_chat import acp_chat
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
    send_message,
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
)
from jiuwenswarm.common.config import (
    _get_evolution_config,
    agent_file_read_backend_is_local,
    get_agent_file_read_backend,
    get_config,
    get_default_models,
    get_evolution_enabled,
    get_evolution_review_trigger_enabled,
    get_evolution_signal_trigger_enabled,
    get_passive_skill_evolution_triggers,
    get_skill_evolution_enabled,
    get_jiuwenbox_startup_mode,
    get_sandbox_endpoint,
    get_sandbox_launcher_params,
    get_sandbox_launcher_type,
    get_sandbox_runtime,
    get_sandbox_startup_mode,
    is_dll_sandbox_enabled,
    get_skill_create_enabled,
    get_skill_sleep_call_threshold,
    get_skill_sleep_config,
    coerce_config_bool,
    _get_ttse_config,
    get_ttse_embedding_config,
    get_ttse_enabled,
    is_subagent_mirror_child_stream_enabled,
    is_subagent_runtime_enabled,
    subagent_runtime_limits,
    resolve_config_env_vars,
    resolve_string_or_list_config,
)
from jiuwenswarm.common.mcp_config import (
    CONNECTOR_DISCOVERY_FAILED,
    CONNECTOR_NO_TOOLS,
    CONNECTOR_RUNTIME_PARAMS_INVALID,
    MCP_REGISTRY_REQUEST_TOOL_ID_PREFIX,
    OfficeClawMcpRegistration,
    RequestScopedOfficeClawMcpTool,
    acquire_request_scoped_mcp_session,
    bind_active_office_claw_mcp_tools,
    build_mcp_server_config,
    clear_agent_office_claw_tool_ids,
    extract_enabled_mcp_server_entries,
    extract_office_claw_mcp,
    extract_request_mcp_servers,
    filter_request_mcp_servers_by_template,
    is_asyncio_outer_cancellation,
    is_request_scoped_mcp_tool_id,
    list_office_claw_mcp_tools,
    list_request_mcp_server_tools,
    preflight_mcp_server_reachable,
    publish_live_office_claw_allowlist,
    publish_request_scoped_mcp_registration,
    replace_request_scoped_mcp_registration,
    revoke_request_scoped_mcp_registration,
    register_live_office_claw_tool_instance,
    release_request_scoped_mcp_sessions,
    revoke_live_office_claw_allowlist,
    set_agent_office_claw_tool_ids,
    unregister_live_office_claw_tool_instance,
    validate_office_claw_mcp_config,
    _positive_timeout_s,
)
from jiuwenswarm.common.mcp_server_registry import (
    DisabledMcpServerError,
    McpRegistryChatError,
    McpServerDeclaration,
    UnknownMcpServerError,
    deepresearch_connect_params,
    extract_mcp_runtime_params,
    extract_mcp_server_list,
    extract_mcp_tool_scope,
    get_mcp_server_registry,
    is_office_claw_entry_name,
    resolve_runtime_params,
    retire_request_owned_mcp_workers,
    runtime_delivery,
)
from jiuwenswarm.server.runtime.agent_adapter.deepagent_task_plan_binding_patch import (
    apply_deepagent_task_plan_binding_patch,
)
from jiuwenswarm.common.mcp_call_timeout_patch import apply_mcp_call_timeout_patch
from jiuwenswarm.common.task_loop_config import resolve_task_loop_completion_timeout
from jiuwenswarm.server.runtime.mcp.apps import apply_mcp_apps_patch
from jiuwenswarm.common.mcp_http_hook import apply_mcp_http_auth_patch
from jiuwenswarm.common.mcp_tool_list_refresh_patch import (
    apply_mcp_tool_list_refresh_patch,
    refresh_registered_mcp_tool_lists,
    resolve_mcp_tool_list_ttl_s,
)
from jiuwenswarm.perf.context import DeepResearchReportType
from jiuwenswarm.perf.context import get_current_llm_call
from jiuwenswarm.perf.interface_hooks import (
    clear_perf_summary_context,
    finalize_perf_summary_request,
    has_request_in_flight,
    mark_request_first_answer,
    mark_request_first_byte,
    mark_request_stage,
    merge_perf_summary_usage_fallback,
    maybe_mark_answer_first_byte,
    record_deepresearch_sdk_token_usage,
    record_stream_context_usage,
    record_stream_metric,
    set_perf_summary_context,
    snapshot_perf_summary_usage,
)
from jiuwenswarm.agents.harness.common.tools.deepresearch.usage import (
    normalize_workflow_llm_token_usage,
)
from jiuwenswarm.common.reasoning_injector import build_reasoning_model_request_kwargs
from jiuwenswarm.server.runtime.agent_adapter.sysop_builder import (
    build_filesystem_policy,
    create_local_sysop_card,
    create_sandbox_sysop_card,
    resolve_plugin_backend,
)
from jiuwenswarm.server.sandbox_lifecycle import SandboxBackendConfigError
from jiuwenswarm.server.runtime.context_read_patch import apply_context_read_patch
from jiuwenswarm.server.runtime.memory_init_patch import apply_memory_init_patch
from jiuwenswarm.agents.harness.common.auto_harness.service import _HARNESS_PACKAGES_FILE
from jiuwenswarm.agents.harness.common.plugins.rail_manager import get_rail_manager
from jiuwenswarm.server.runtime.runtime_scope import RuntimeScopeKey
from jiuwenswarm.server.runtime.skill_turbo.permission_bridge import (
    SKILL_TURBO_MODEL_IDENTITY_KEY as _SKILL_TURBO_MODEL_IDENTITY_KEY,
)
from jiuwenswarm.server.runtime.skill_turbo.hitl_dedup import OuterCallIDDeduplicator
# 中断恢复体系（从 enterprise_dev 全量迁移，已剥离 QA）
from jiuwenswarm.server.runtime.agent_adapter.interrupt_resume_helpers import (
    prepare_interrupt_resume_for_request,
    set_todo_resume_snapshot_pending,
)
from jiuwenswarm.server.runtime.agent_adapter.stale_todo_cleanup_helpers import (
    prepare_stale_todo_cleanup_for_request,
    adapter_ckpt_light_enabled,
)
from jiuwenswarm.agents.harness.common.tools.todo_resume import (
    filter_todos_for_execution,
    get_todo_generation_token,
)
from jiuwenswarm.server.runtime.agent_adapter.plan_pause_helpers import (
    build_paused_plan_decision_prompt_from_session_snapshot,
    cancel_pending_todos_on_tool,
    clear_interrupt_recovery_injected,
    clear_plan_pause_file,
    clear_plan_pause_on_session,
    clear_session_interrupt_state,
    clear_task_plan_on_state,
    is_interrupt_recovery_injected,
    mark_interrupt_recovery_injected,
    merge_supplementary_into_request_params,
    persist_checkpoint_for_session,
    post_agent_execute_for_session,
    read_plan_pause_from_file,
    read_plan_pause_from_session,
    repair_task_plan_after_pause,
    resolve_context_engine,
    write_plan_pause_to_session,
    snapshot_and_isolate_unfinished_todos,
    write_plan_pause_to_file,
    _resolve_session_for_checkpoint,
)
from jiuwenswarm.server.runtime.agent_adapter.session_flag_proxy import build_flag_proxy
from jiuwenswarm.server.runtime.agent_adapter.interrupt_state_machine import (
    PHASE_CANCELLED,
    PHASE_PAUSED,
    PHASE_RESUMED,
    PHASE_SUPPLEMENTED,
    get_interrupt_phase,
    is_interrupt_terminal,
    mark_interrupt_paused,
    mark_interrupt_resumed,
    mark_interrupt_idle,
    mark_interrupt_supplemented,
    mark_interrupt_cancelled,
)
from jiuwenswarm.gateway.cron import CronTargetChannel
from jiuwenswarm.common.schema.agent import AgentRequest, AgentResponse, AgentResponseChunk
from jiuwenswarm.common.schema.message import ReqMethod
from jiuwenswarm.server.runtime import session_prepare_tracker
from jiuwenswarm.perf.timing_log import emit_timing
from jiuwenswarm.server.runtime.skill.skill_prebuilt import (
    SkillPrebuiltSynchronizer,
    is_skill_prebuilt_tenant,
    parse_agent_skill_prebuilt,
)
from jiuwenswarm.common.utils import (
    fill_template_defaults,
    get_agent_evolution_trajectories_dir,
    get_agent_root_dir,
    get_agent_sessions_relative_dir,
    get_agent_skills_dir,
    get_agent_workspace_dir,
    collapse_nested_agent_workspace_dir,
    get_builtin_skills_dir,
    get_checkpoint_dir,
    get_default_project_session_workspace_dir,
    get_env_file,
    get_runtime_state_path,
    get_user_workspace_dir,
    resolve_tenant_sessions_dir,
    reset_free_search_runtime_flags,
    resolve_agent_registered_skill_dirs,
    merge_shared_skills_trusted_dirs,
    load_yaml_dict,
    resolve_shipped_template_config_path,
)
from jiuwenswarm.dotenv_early import load_dotenv_runtime

load_dotenv_runtime(dotenv_path=get_env_file(), override=True)
reset_free_search_runtime_flags()

TodoModifyTool = CompatibleTodoModifyTool
install_todo_modify_compat_patch()
install_evolution_rail_kwargs_compat()

_react_config = get_config().get("react", {})

logger = logging.getLogger(__name__)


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


_RESOLVED_ARTIFACT_DIRS: dict[str, str] = {}


def _resolve_artifact_dir(path: str) -> str:
    """Resolve a workspace path once; deep research asks for it several times per turn.

    Only absolute paths are cached: a relative path resolves against the process cwd.
    """
    expanded = Path(path).expanduser()
    if not expanded.is_absolute():
        return str(expanded.resolve())
    key = str(expanded)
    resolved = _RESOLVED_ARTIFACT_DIRS.get(key)
    if resolved is None:
        resolved = str(expanded.resolve())
        if len(_RESOLVED_ARTIFACT_DIRS) >= 256:
            _RESOLVED_ARTIFACT_DIRS.clear()
        _RESOLVED_ARTIFACT_DIRS[key] = resolved
    return resolved


def _permissions_sessions_dir_for_request(request: AgentRequest) -> Path:
    """解析当前请求所属租户的会话根，供授权模式读取与持久化共用。"""
    from jiuwenswarm.server.runtime.tenant_agent_pool import TenantAgentPool

    agent_id, service_id, workspace_key = TenantAgentPool.extract_ids(request)
    return resolve_tenant_sessions_dir(
        workspace_key,
        service_id=service_id,
        agent_id=agent_id,
    )


def _is_prepare_tracked_chat(request: AgentRequest | None) -> bool:
    return (
        getattr(request, "channel_id", None) == "officeclaw"
        and getattr(request, "req_method", None) == ReqMethod.CHAT_SEND
    )


def _log_prepared_session_result(
    sid: str, *, rid: str | None, reloaded: bool, wait_ms: float,
) -> None:
    entry = session_prepare_tracker.take(sid) or {}
    join_wait_ms = entry.get("join_wait_ms")
    if reloaded:
        result = "hit_reloaded"
    elif join_wait_ms is not None:
        result = "joined"
    else:
        result = "hit"
    total_wait_ms = wait_ms + (join_wait_ms or 0.0)
    logger.info(
        "[session.prepare] chat result=%s session_id=%s wait_ms=%.0f",
        result,
        sid,
        total_wait_ms,
    )
    emit_timing(
        "agent.session.prepare_wait", total_wait_ms, status=result, sid=sid, rid=rid,
    )


def _validate_call_goal_rail_contract(rails: list) -> None:
    """call_goal 门控 rail 执行序契约的显式校验（bugfix 留档 B_10）。

    ProgressiveToolRail 与 StreamEventRail 依赖「同 priority + 注册序」
    （rail 按 priority 降序、同值保序执行）：progressive 在前保证其
    before_model_call 先把过滤后的可见工具集写回 ctx.inputs.tools，
    _ensure_tool_call_goal_prompt 才能依据过滤后可见集门控团队条款。
    错序或 priority 改动会让门控读到过滤前全量集——团队场景重新注入
    幽灵工具引导且静默失败；本函数把该隐式契约固化为装配期报错。

    只约束 deep/flash 装配链路（_build_agent_rails 末尾调用）：code 适配器
    重写 _build_agent_rails 自建 rail_infos（_stream_event_rail 固定前段
    注册、_progressive_tool_rail 仅 normal/plan 末尾追加），注册序与本
    契约相反，但 code 模式工具面无团队工具（spawn_teammate / build_team
    仅团队装配注册），门控 team_tools_present 恒 False、不受 progressive
    执行序影响——code 链路不经本校验，否则 normal/plan 装配被误伤
    （挂在共用的 _instantiate_rails 会让 code 实例化直接 RuntimeError）。
    """
    positions: dict = {}
    priorities: dict = {}
    for idx, rail in enumerate(rails):
        if isinstance(rail, ProgressiveToolRail):
            positions.setdefault("progressive", idx)
            priorities.setdefault("progressive", rail.priority)
        elif isinstance(rail, JiuSwarmStreamEventRail):
            positions.setdefault("stream", idx)
            priorities.setdefault("stream", rail.priority)
    if len(positions) < 2:
        # 单侧缺席（如 progressive 构建失败被跳过）无从谈错序，放行。
        return
    violated = priorities["progressive"] < priorities["stream"] or (
        priorities["progressive"] == priorities["stream"]
        and positions["progressive"] > positions["stream"]
    )
    if violated:
        raise RuntimeError(
            "rail order contract violated: ProgressiveToolRail must execute before "
            "StreamEventRail (priority desc + stable order), otherwise call_goal "
            "gating reads the unfiltered tool face and team clauses inject "
            "ghost-tool guidance (B_10)"
        )


class JiuWenSwarmDeepAdapter:

    # auto_harness / agent_ws_server 通过 getattr(类, ...) 查找，拆分后需挂回类属性。
    _parse_stream_chunk = staticmethod(_parse_stream_chunk)
    _build_model_from_entry = staticmethod(_build_model_from_entry)
    # 跨模块调用使用公开入口；保留旧名称以兼容既有宿主装配。
    build_model_from_entry = staticmethod(_build_model_from_entry)
    shutdown_context_session_memory = staticmethod(shutdown_context_session_memory)
    _build_model_routing = staticmethod(_build_model_routing)
    _build_disabled_tools_rail = staticmethod(_build_disabled_tools_rail)
    _register_agent_owned_tool = staticmethod(_register_agent_owned_tool)
    _register_shared_tool = staticmethod(_register_shared_tool)
    _build_request_summary_rail = staticmethod(_build_request_summary_rail)
    _browser_runtime_enabled = staticmethod(_browser_runtime_enabled)
    _resolve_prompt_channel = staticmethod(_resolve_prompt_channel)
    _sync_browser_runtime_environment = staticmethod(_sync_browser_runtime_environment)
    _build_response_prompt_rail = staticmethod(_build_response_prompt_rail)
    _build_stream_event_rail = staticmethod(_build_stream_event_rail)
    _build_context_overflow_recovery_rail = staticmethod(_build_context_overflow_recovery_rail)
    _build_security_rail = staticmethod(_build_security_rail)
    _build_eternal_conversation_rail = staticmethod(_build_eternal_conversation_rail)
    _is_acp_tool_profile = staticmethod(_is_acp_tool_profile)
    _resolve_enable_subagent_runtime = staticmethod(_resolve_enable_subagent_runtime)
    _is_subagent_default_enabled = staticmethod(_is_subagent_default_enabled)
    supports_pending_reload = staticmethod(supports_pending_reload)
    _is_subagent_enabled = staticmethod(_is_subagent_enabled)
    _build_mcp_server_config = staticmethod(_build_mcp_server_config)
    _extract_enabled_mcp_server_entries = staticmethod(_extract_enabled_mcp_server_entries)
    _deepresearch_requires_todo_owner: ClassVar[bool] = False
    # 只有实际 Flash Adapter 延迟图片 SDK 初始化，其他 Adapter 在构造时完成。
    _defer_image_sdk_imports: ClassVar[bool] = False
    SESSION_ADAPTER_IDLE_TTL_SEC = _session_adapter_idle_ttl_default()
    SESSION_ADAPTER_EVICT_BATCH_SIZE = 3
    SESSION_ADAPTER_RELOAD_RETRY_INTERVAL_SEC = 30.0
    SESSION_ADAPTER_LOOP_REBUILD_CLEANUP_TIMEOUT_SEC = 5.0
    # session.prepare 建好后一直没等到对话的实例，到点按空闲淘汰同款守卫回收。
    PREPARED_SESSION_UNUSED_TTL_SEC = 600.0
    PREPARED_SESSION_RECLAIM_RETRY_SEC = 60.0
    _RUNTIME_STATE_WRITE_LIMIT = threading.BoundedSemaphore(2)

    """Deep SDK 适配器，实现 AgentAdapter 协议.

    封装所有 Deep SDK 专属逻辑：
    - DeepAgent 实例生命周期管理
    - Deep runtime tools 注册
    - Deep stream event 解析
    - Deep evolution 绑定
    - Deep interrupt / user_answer 处理
    """

    def _install_file_soft_delete(self) -> None:
        """开关为真时把软删除 DLL 装进当前进程。失败只记日志，下次创建会再试。

        仅个人版。企业版不在 Windows 上运行，没有回收站。
        """
        if is_enterprise() or sys.platform != "win32":
            return
        try:
            from jiuwenswarm.common.config import get_file_soft_delete_settings

            enabled, archive = get_file_soft_delete_settings(
                get_config(),
                workspace_dir=getattr(self, "_workspace_dir", None),
            )
            if not enabled:
                return
            from jiuwenbox.supervisor.win_softdelete import (
                dll_path as jiuwenbox_soft_delete_dll_path,
                install_win_soft_delete,
            )

            os.environ.setdefault(
                "JIUWENBOX_SOFT_DELETE_DLL",
                str(jiuwenbox_soft_delete_dll_path()),
            )
            install_win_soft_delete(archive)
        except Exception:
            logger.warning(
                "[JiuWenSwarmDeepAdapter] soft-delete DLL was not installed; deletes stay physical",
                exc_info=True,
            )

    def __init__(
        self,
        workspace_dir: str | None = None,
        agent_id: str | None = None,
        service_id: str | None = None,
    ) -> None:
        if not self._defer_image_sdk_imports:
            from jiuwenswarm.agents.harness.common.tools.image_tools import _ensure_image_dependencies

            _ensure_image_dependencies()

        # Apply the MCP per-call timeout patch once per process: remote HTTP
        # call_tool/list_tools use asyncio.wait_for (not anyio.fail_after on
        # the transport; that collides with SDK cancel scopes). Timeout force-
        # invalidates the session so the next call can reconnect
        # (TC_MCP_CALL_014). AbilityManager __init_subclass__ hook is a
        # classmethod. Honors config ``timeout_s``. Idempotent (_PATCHED).
        apply_mcp_call_timeout_patch()
        # MCP Apps: tag UI-linked MCP tool results with an ``mcp_app`` block
        # (resourceUri + raw CallToolResult) for the web renderer. Idempotent.
        apply_mcp_apps_patch()
        # 企业 MCP 模板：远端 list_tools 结果可按 TTL 刷新进 ResourceMgr，
        # 避免会话中途新加工具一直看不到。幂等。
        apply_mcp_tool_list_refresh_patch()
        # MCP HTTP 出口埋点（before_mcp_http）：扩展可逐请求改写发往 MCP 的
        # 鉴权头（短时令牌 / 每请求签名）。协议头与 Content-Type 等由宿主保留。
        # 幂等；扩展未注册时零副作用。
        apply_mcp_http_auth_patch()
        # 绑定交互续轮的 task id 到 TaskPlan 任务，使外层循环收敛。幂等。
        apply_deepagent_task_plan_binding_patch()
        self._instance: DeepAgent | None = None
        self._project_dir: str | None = None
        # 多租户：调用方（企业版 AgentManager / 个人版 TenantAgentPool）显式
        # 传入的隔离 workspace 优先，均未传时才回退全局默认工作区。此前个人版
        # 被企业门禁挡掉、强制落全局默认，导致 officeclaw 租户请求的记忆文件
        # 与索引全写进 agent_default。agent_id / service_id 保持企业语义不变
        # （个人版的租户身份经 env 命名空间传递，不走这两个字段）。
        enterprise = is_enterprise()
        # 空记忆库拷模板、建库放线程、第一句回复不等建库：个人版同样需要。
        apply_memory_init_patch()
        if enterprise:
            # 读人设文件时跳过跨进程读写锁。仅企业版。
            apply_context_read_patch()
        if workspace_dir:
            self._workspace_dir: str = str(
                collapse_nested_agent_workspace_dir(workspace_dir)
            )
        else:
            self._workspace_dir: str = str(
                collapse_nested_agent_workspace_dir(get_agent_workspace_dir())
            )
        self._agent_id = agent_id if enterprise else None
        self._service_id = service_id if enterprise else None
        self._agent_name: str = "main_agent"
        # 是否是 code-agent 形态. 基类 (deep adapter) 默认 False, 由子类
        # JiuwenSwarmCodeAdapter 在 __init__ 里改成 True. 该字段透传给
        # sysop_builder 的 ``build_filesystem_policy`` / ``create_sandbox_
        # sysop_card``, 决定沙箱挂的"主写入根"是用户工程目录 (project_dir,
        # code-agent 场景) 还是 agent 自己的 workspace 目录 (deep agent
        # 场景). 单点 source-of-truth, 避免分布在多个方法里靠 isinstance
        # 或字符串嗅探 agent_name 反推。
        self._is_code_agent: bool = False
        self._sandbox_active_workspace_root: str | None = None
        # 已经成功补过沙箱策略的宿主工作区。只在 ``_reconcile_sandbox`` 成功后推进：
        # 重建失败时下一轮还要再试，否则宿主挂载的插件载体一直停在旧的项目目录上。
        self._sandbox_reconciled_workspace: str | None = None
        # 宿主挂载的插件载体：当前 sandbox policy 对应的会话工作区。policy 在创建
        # 沙箱时下发，插件路径不支持运行时热更，工作区变化必须重建 sysop
        # （见 _sync_sandbox_workspace）。
        self._sandbox_bound_workspace: str | None = None
        self._vision_tools_registered: bool = False
        self._audio_tools_registered: bool = False
        self._video_tool_registered: bool = False
        self._image_gen_tool_registered: bool = False
        self._model: Model | None = None
        self._model_client_config: ModelClientConfig | None = None
        self._model_request_config: ModelRequestConfig | None = None
        self._config_base_cache: dict[str, Any] | None = None
        self._startup_config_base: dict[str, Any] | None = None
        self._model_config_source: str = "config.yaml"
        self._enterprise_config: Any = None
        self._enterprise_config_resource_id: str | None = None
        self._config_cache: dict[str, Any] = {}
        self._filesystem_rail: SysOperationRail | None = None
        self._progressive_tool_rail: ProgressiveToolRail | None = None
        self._deepresearch_execution_rail: DeepResearchExecutionRail | None = None
        self._disabled_tools_rail: DisabledToolsRail | None = None
        self._skill_rail: SkillUseRail | None = None
        self._enabled_skills: list[str] | None = None
        # 串行化 refresh_enabled_skills_from_db 的整段执行（DB 读 → enabled 写 →
        # rail 换装）：同轮 push、轮边界刷新与会话内安装回调可能并发进入同一
        # adapter，换装段 unregister→register→赋值间有 await 挂起点。
        self._skill_refresh_lock = asyncio.Lock()
        self._skill_authorization_rail: Any = None
        # 企业预置 Skill 名快照（安装账本 source_type=prebuilt），供动态授权
        # trust 判定使用；由白名单同步/热刷新/_refresh_skill_identity 维护。
        self._prebuilt_skills: set[str] = set()
        self._stream_event_rail: JiuSwarmStreamEventRail | None = None
        # T1 出口归一化 rail：priority=82，归一所有工具结果为统一 schema
        # （GitCode openJiuwen/jiuwenswarm#5243 v3.0 §4）
        self._tool_result_normalize_rail: Any | None = None
        # ask_user 卡片序号：同一外层 tool_call_id 的第 N 次中断共用同一 id，
        # 卡片 request_id 以 {id}#{n} 区分（跨请求存续，见 should_skip_duplicate_ask_user）
        # 序号计数收口至 OuterCallIDDeduplicator（derive + seq 单一实现），
        # _ask_user_card_seq 作为 thin delegate property 暴露（守护测试直接断言）
        self._outer_call_dedup = OuterCallIDDeduplicator()
        # HITL 中断实例活性注册表（tcid 双轨分离的活性半边）：
        # 同一 base tool_call_id 同一时刻至多一张活卡（新卡发出即取代旧卡）。
        #   _hitl_card_instances: final_id -> base tcid（卡片身份登记）
        #   _hitl_base_live_instance: base tcid -> 当前活卡 final_id
        #   _hitl_base_live_questions: base tcid -> 当前活卡 questions_key
        #     （挂起表复用判定：resume 重放撞见同 base 同 questions 的挂起卡
        #     → 重发原卡而非生成新代，见 _dedupe_ask_user_card 复用分支）
        #   _hitl_dead_card_ids: 已死卡 final_id（被新卡取代/终态/轮次结束）
        # 应答到达时（guard_stale_interrupt_response）：命中死卡 → stale 拒绝，
        # 不进 runtime 重放——切断"点一张旧卡 → resume → 再弹新卡"反馈循环。
        # 作答被接受时（_consume_hitl_live_card_for_answer）：挂起表销毁该
        # base 条目（不进死卡集）——回答了"还挂着没有"，而非"发过没有"。
        # 内存态：进程重启后失效（fail-open，由磁盘态相位守卫兜底）。
        self._hitl_card_instances: dict[str, str] = {}
        self._hitl_base_live_instance: dict[str, str] = {}
        self._hitl_base_live_questions: dict[str, str] = {}
        self._hitl_dead_card_ids: set[str] = set()
        self._task_execution_rail: TaskExecutionRail | None = None
        self._skill_turbo_prompt_rail: Any = None
        self._skill_turbo_delivery_summary_rail: Any = None
        self._skill_protocol_prompt_rail: Any = None
        self._request_summary_rail: Any | None = None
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
        self._context_assemble_rail: ContextAssembleRail | None = None
        self._context_assemble_mode: str | None = None
        self._context_processor_rail: ContextProcessorRail | None = None
        self._eternal_conversation_rail: EternalConversationRail | None = None
        self._eternal_conversation_enabled: bool = False
        self._runtime_prompt_rail: RuntimePromptRail | None = None
        self._response_prompt_rail: ResponsePromptRail | None = None
        self._personal_context_rail: PersonalContextRail | None = None
        self._personal_context_rail_lock = asyncio.Lock()
        # im_search tools ride the PersonalContext switch: mounted only while
        # the rail is registered, reclaimed through the standard tool-group
        # teardown so configure-rebuild stays consistent.
        self._im_search_tools: list[Any] = []
        self._im_search_tools_registered: bool = False
        self._security_rail: SecurityRail | None = None
        self._memory_rail: MemoryRail | None = None
        self._external_memory_rail: Any = None
        self._external_memory_rail_registered: bool = False
        # OfficeAceUserProfileRail：按 config 注册，在 before_model_call 内按需拉取，
        # 无后台任务；不随一般热重载销毁，以保留刷新冷却状态。
        self._office_ace_user_profile_rail: Any = None
        self._office_ace_user_profile_rail_registered: bool = False
        # 记忆 embedding 配置指纹：用于检测 embed 段变化并据此重建 MemoryRail。
        # 重建 rail 才能让 _embedding_config 刷新；否则换 endpoint 时 rail 复用旧配置。
        self._memory_embedding_fingerprint: str = ""
        # 最近一次请求使用的 mode：reload 时无 runtime_config 上下文，靠它主动刷新 memory rail。
        self._last_mode: str | None = None
        # PersonalContext is controlled by the Host runtime switch.  Keep the
        # last control-plane snapshot here so the disabled path never mounts a
        # rail merely because an Agent mode request arrived.
        self._personal_context_runtime_enabled: bool = False
        # 延时重索引任务（debounce）：连续改多次 embedding 只在最后一次后跑一次。
        self._memory_reindex_task: asyncio.Task | None = None
        self._llm_retry_rail: LLMRetryRail | None = None
        self._circuit_breaker_rail: CircuitBreakerRail | None = None
        self._heartbeat_rail: HeartbeatRail | None = None
        self._skill_evolution_rail: SkillEvolutionRail | None = None
        self._evolution_interrupt_rail: EvolutionInterruptRail | None = None
        self._ttse_rail: Any | None = None
        self._pending_auto_rebuild_jobs: dict[str, AutoRebuildJob] = {}
        self._auto_rebuild_lock = asyncio.Lock()
        self._auto_rebuild_task: asyncio.Task | None = None
        # Entry ids already pushed as ``chat.evolution_generated`` (skill\\0id).
        self._auto_evolution_generated_ids: set[str] = set()
        self._skill_create_rail: SkillCreateRail | None = None
        self._subagent_rail: SubagentRail | None = None
        self._ask_user_rail: StructuredAskUserRail | None = None
        self._permission_rail: Any = None
        self._agent_permissions_body: dict[str, Any] | None = None
        self._permissions_persist_agent_id: str | None = None
        # Enterprise triad for resolve_permission_key; personal keeps empty.
        self._permission_routing: dict[str, str] = {}
        self._skill_active_state_rail: SkillActiveStateRail | None = None
        self._skill_sleep_rail: SkillSleepRail | None = None
        self._skill_credential_injection_rail: SkillCredentialInjectionRail | None = None
        self._avatar_rail: Any = None
        self._tool_cards = None
        self._evolution_watcher_tasks: set[asyncio.Task] = set()
        # Active passive-evolution watcher ownership by (channel_id, session_id).
        # A resumed request gets a new request-id; the old paused stream's watcher
        # must be superseded instead of idling until the host timeout.
        self._evolution_watchers: dict[tuple[str, str], asyncio.Task] = {}
        # SkillSleep background tasks are tracked separately from passive-evolution
        # watchers so disabling the evolution switch can stop sleep work without
        # broadening watcher teardown semantics.
        self._skill_sleep_tasks: set[asyncio.Task] = set()
        self._ttse_cleanup_tasks: set[asyncio.Task] = set()
        self._sys_operation = None
        self._sys_operation_card: SysOperationCard | None = None
        # 沙箱后端声明的工作区缓存：后端声明及其配置不随请求变化，只解析一次。
        self._remote_workspace_resolved: bool = False
        self._remote_workspace_value: str | None = None
        # 专供 rail 使用的本地 sysop（忽略沙箱配置；与 self._sys_operation 可不同）
        self._local_sys_operation: SysOperation | None = None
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
        self._session_parent_adapter: "JiuWenSwarmDeepAdapter | None" = None
        # Session child only: the loop its DeepAgent interaction was started on.
        # The DeepAgent's output queue, locks and background tasks bind to that
        # loop; a request on any other loop must rebuild the child (issue13).
        self.owner_event_loop: asyncio.AbstractEventLoop | None = None
        # Session child only: a request hit a cross-loop RuntimeError, so the
        # next request must rebuild this child instead of failing again.
        self._event_loop_poisoned: bool = False
        # Parent-only: cron/tool pause pins so eviction and session lookup keep the owner.
        self._sessions_awaiting_tool_permission: set[str] = set()
        self._steering_control: SteeringSession | None = None
        self._parent_session_id: str | None = None
        # 业务对话 ID（thread_id）：由 mark_as_session_scoped 从 bootstrap request 透传。
        # PC 端 OfficeAce 记忆 sync_turn 上报 pc-threads/{thread_id}/messages 用它，
        # 与 session_id（thread_id 的 sha256 哈希、不可逆）互为补充。
        self._parent_thread_id: str | None = None
        # Active request-scoped OfficeClaw MCP registration for this session
        # adapter. Used for safe short-name cleanup and diagnostics; invoke
        # allowlisting is enforced via bind_active_office_claw_mcp_tools.
        self._active_office_claw_mcp: OfficeClawMcpRegistration | None = None
        self._deepresearch_mcp_snapshot = None
        # Tenant tip namespace for Track-B env reads (sync_agents_configs).
        # Defaults match unbound single-tenant; AgentManager / copy_tenant_env_bindings_from
        # overwrite for per-agent scopes.
        self._env_agent_id: str = "default"
        self._env_service_id: str = "default"
        self._workspace_key: str = "default"
        self._user_workspace_dir: Any | None = None
        self._checkpointer: Any | None = None
        # Eager lock: lazy None→Lock races let concurrent set_checkpoint callers
        # each create a distinct lock and double-init the checkpointer.
        self._checkpoint_init_lock = asyncio.Lock()
        self._rsi_harness_lock = asyncio.Lock()
        self._rsi_session_harness_id: str = ""
        self._rsi_harness_install_id: str | None = None
        self._rsi_harness_config_path: str | None = None
        self._rsi_harness_load_record: Any | None = None
        # Root-adapter-only: its own DeepAgent is built on demand (see
        # ``ensure_instance``), so the chat path does not pay for an instance it
        # never runs on.
        self._root_instance_requested: bool = False
        self._root_instance_lock: asyncio.Lock | None = None
        self._session_adapters: dict[str, JiuWenSwarmDeepAdapter] = {}
        self._session_adapter_locks: dict[str, asyncio.Lock] = {}
        # The loop each session lock belongs to, and locks of loops that have
        # handed the session to another loop but still run (issue13).
        self._session_adapter_lock_loops: weakref.WeakKeyDictionary[
            asyncio.Lock, asyncio.AbstractEventLoop
        ] = weakref.WeakKeyDictionary()
        self._session_adapter_parked_locks: dict[
            tuple[str, asyncio.AbstractEventLoop], asyncio.Lock
        ] = {}
        self._session_adapter_last_used: dict[str, float] = {}
        self._session_adapter_config_version: int = 0
        self._session_adapter_versions: dict[str, int] = {}
        self._session_adapter_reload_failures: dict[str, tuple[int, float]] = {}
        self._prepared_unused_session_timers: dict[str, asyncio.TimerHandle] = {}
        self._prepared_session_background_tasks: set[asyncio.Task] = set()
        self._prepared_reloading_session_ids: set[str] = set()
        # Skill allow-list stamp for enterprise prebuilt tenants: install bumps
        # the root version; existing session adapters catch up lazily on the
        # next turn (see ``_refresh_session_skills_if_stale``). No fan-out push.
        self._skill_enabled_version: int = 0
        self._session_skill_versions: dict[str, int] = {}
        self._session_skill_refresh_failures: dict[str, tuple[int, float]] = {}
        self._pending_session_reload_config_base: dict[str, Any] | None = None
        self._pending_session_reload_env_overrides: dict[str, Any] | None = None
        # Hot-reload deferral: (config_base, env_overrides) while this adapter is busy.
        self._pending_reload: tuple[dict[str, Any] | None, dict[str, Any] | None] | None = None
        self._chat_browser_runtime_pin: Any | None = None
        self._reload_lock = asyncio.Lock()
        self._working_checker: Callable[[], bool] | None = None
        self._session_instance_config: dict[str, Any] | None = None
        self._session_instance_mode: str = "agent"
        self._session_instance_sub_mode: str | None = None
        # Fail closed after a rewrite checkpoint rollback cannot be proven
        # durable.  The parent evicts this child immediately after the request;
        # until then, every direct message entry point refuses the stale state.
        self._deepresearch_rewrite_tx_uncertain: bool = False
        self._xiaoyi_phone_tools_registered: bool = False
        self._paid_search_registered: bool = False
        self._paid_search_tool: Any | None = None
        self._symphony_tools: list[Any] = []
        self._symphony_tools_registered: bool = False
        self._symphony_orchestration_rail = None
        self._skill_retrieval_tools_registered: bool = False
        self._skill_retrieval_tools: list[Any] = []
        self._skill_retrieval_prompt_rail: SkillRetrievalPromptRail | None = None
        self._context_overflow_recovery_rail: ContextOverflowRecoveryRail | None = None
        self._skill_manager: SkillManager | None = None
        self._a2x_client: Any | None = None
        self._a2x_config: dict[str, Any] = {}
        self._a2x_blank_service_id: str = ""
        self._a2x_blank_dataset: str = ""
        self._cron_runtime = CronRuntimeBridge()
        self._runtime_cron_tool_context = _RuntimeCronToolContext(
            tool_scope=f"runtime_{id(self):x}",
        )
        # Per-session-adapter snapshot of the current chat request's route,
        # captured from request.* at request entry. Used by
        # _get_deepresearch_tool_context() so deepresearch_stream progress
        # pushes bind to the originating session/request even when concurrent
        # requests leak module-level _CRON_TOOL_* bindings into background
        # tool tasks. Plain attribute (not ContextVar): per-session-scoped,
        # no propagation/reset concerns. Cron-triggered paths don't set this
        # and fall back to _runtime_cron_tool_context.
        self._current_request_route: dict[str, str] = {}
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
        self._model_identity_to_keys: dict[str, list[str]] = {}
        # 同 identity 下「凭证指纹 → cache key」：等价 owner 复用同一 key，不重复 append。
        self._model_identity_owners: dict[str, dict[str, str]] = {}
        self._model_entry_by_ref: dict[str, dict[str, Any]] = {}
        self._applied_model_refs: set[str] = set()
        # Per-session window override snapshots (no sticky selected/catalog).
        # See deep/context_window.py and server docs/specs/S_06_*.
        self._context_window_override_snapshots: dict[str, dict[str, Any]] = {}
        # Optional lite/pro mapping from models.defaults[].tier for task_tool.
        self._tier_model_cache: dict[str, Model] = {}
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

    def _skill_envs_provider(self) -> dict[str, dict[str, str]]:
        if self._skill_credential_injection_rail is None:
            return {}
        return self._skill_credential_injection_rail.get_skill_envs()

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

    def _resolve_skill_dirs(self, extra_skill_dir: str | None = None) -> list[str]:
        """解析 SkillUseRail / evolution 使用的 skills 目录列表.

        Align with OfficeClaw tip: when ``JIUWEN*_SHARED_SKILLS_DIRS`` is set
        (e.g. office-claw-skills), those roots are used instead of only the
        empty workspace skills folder.
        """
        if is_skill_prebuilt_tenant(self._agent_id, self._service_id):
            skills_dirs = [str(Path(self._workspace_dir) / "skills")]
        else:
            skills_dirs = [str(p) for p in resolve_agent_registered_skill_dirs()]
        if extra_skill_dir:
            skills_dirs.append(extra_skill_dir)
        return skills_dirs

    def _prebuilt_skill_dirs_snapshot(self) -> list[str]:
        """企业预置 Skill 目录快照（workspace/skills/<name>），供 trust 判定。"""
        base = Path(self._workspace_dir) / "skills"
        return [str(base / name) for name in sorted(self._prebuilt_skills) if name]

    def _trusted_skill_dirs(self) -> list[str]:
        """可信技能目录：内置技能目录 + 沙箱后端声明的技能根。

        脑手分离下技能的 SKILL.md 与权限声明只在载体内，目录是
        ``<后端声明的工作区>/skills/<name>``，永远落不进宿主的内置/预置目录，
        trust 判定会一律落到「外部」，沙箱技能因此拿不到「会话内允许」与批准
        复用。这些技能由插件/镜像预置（开箱即用，非用户安装），与内置技能同等
        可信，所以把技能根一并交给 trust 判定。宿主挂载的载体没有远端工作区，
        ``_remote_skills_root()`` 返回 ``None``，这里保持只有内置目录。
        """
        dirs = [str(get_builtin_skills_dir())]
        sandbox_root = self._remote_skills_root()
        if sandbox_root:
            dirs.append(sandbox_root)
        return dirs

    def _skill_installation_snapshot(self) -> list[dict[str, Any]]:
        """读取当前 workspace 安装账本；动态授权不再依赖旧 Gateway DB。"""
        manager = self._skill_manager
        if manager is None:
            return []
        return manager.list_skill_installations()

    def _refresh_prebuilt_skill_snapshot(self) -> None:
        """从当前 workspace 安装账本同步预置 Skill 身份快照。"""
        prebuilt: set[str] = set()
        for row in self._skill_installation_snapshot():
            if str(row.get("source_type") or "").strip() != "prebuilt":
                continue
            name = str(row.get("name") or "").strip()
            if name:
                prebuilt.add(name)
        self._prebuilt_skills = prebuilt

    async def _refresh_skill_identity(self, skill_name: str) -> None:
        """按安装账本校准当前企业 Skill 的预置身份，不改变 Skill 加载集合。"""
        if not is_skill_prebuilt_tenant(self._agent_id, self._service_id):
            return
        name = str(skill_name or "").strip()
        if not name or Path(name).name != name:
            return

        try:
            installed = next(
                (
                    row
                    for row in self._skill_installation_snapshot()
                    if str(row.get("name") or "").strip() == name
                ),
                None,
            )
        except Exception:  # noqa: BLE001 — 账本查询失败保留实例已有快照
            logger.warning(
                "[JiuWenSwarmDeepAdapter] refresh skill identity failed "
                "service_id=%s agent_id=%s skill=%s",
                self._service_id,
                self._agent_id,
                name,
                exc_info=True,
            )
            return

        if (
            installed is not None
            and str(installed.get("source_type") or "").strip() == "prebuilt"
        ):
            self._prebuilt_skills.add(name)
        else:
            self._prebuilt_skills.discard(name)


    def copy_tenant_env_bindings_from(self, source: "JiuWenSwarmDeepAdapter") -> None:
        """Copy tenant tip namespace bindings from another adapter instance."""
        self._env_agent_id = getattr(source, "_env_agent_id", "default")
        self._env_service_id = getattr(source, "_env_service_id", "default")
        self._workspace_key = getattr(source, "_workspace_key", "default")
        user_ws = getattr(source, "_user_workspace_dir", None)
        if user_ws is not None:
            self._user_workspace_dir = user_ws
        # Share the parent's tenant checkpointer so session adapters do not open
        # a second sqlite handle on the same agent .checkpoint path.
        parent_cp = getattr(source, "_checkpointer", None)
        if parent_cp is not None:
            self._checkpointer = parent_cp

    def _bind_checkpointer_to_rails(self) -> None:
        """Wire adapter-local checkpointer into rails (align with test/jiuwenclaw)."""
        stream_rail = getattr(self, "_stream_event_rail", None)
        checkpointer = getattr(self, "_checkpointer", None)
        if stream_rail is not None and checkpointer is not None:
            stream_rail.set_checkpointer(checkpointer)

    def _get_adapter_checkpointer(self) -> Any:
        """Prefer instance checkpointer; fall back to process default only if unset."""
        if self._checkpointer is not None:
            return self._checkpointer
        return CheckpointerFactory.get_checkpointer()

    def _new_session_scoped_adapter(
        self,
        session_id: str,
        *,
        thread_id: str | None = None,
    ) -> "JiuWenSwarmDeepAdapter":
        """Create a child adapter that owns one DeepAgent for a single session."""
        adapter = type(self)()
        # Keep subclass constructors polymorphic while preserving the trusted
        # tenant identity already established on the parent adapter.
        for attribute in ("_workspace_dir", "_agent_id", "_service_id"):
            value = getattr(self, attribute, None)
            if value is not None:
                setattr(adapter, attribute, value)
        adapter.mark_as_session_scoped(session_id, thread_id=thread_id)
        adapter.bind_session_parent_adapter(self)
        # Session adapters must inherit the parent's tenant env namespace. A fresh
        # adapter defaults to default/default and would read placeholder .env
        # model credentials instead of the synced per-agent tip bag.
        adapter.copy_tenant_env_bindings_from(self)
        adapter.set_personal_context_runtime_enabled(
            self._personal_context_runtime_enabled
        )
        if self._skill_manager is not None:
            adapter.set_skill_manager(self._skill_manager)
        return adapter

    def mark_as_session_scoped(
        self,
        session_id: str,
        *,
        thread_id: str | None = None,
    ) -> None:
        self._is_session_scoped_adapter = True
        self._parent_session_id = session_id
        self._parent_thread_id = thread_id

    def bind_session_parent_adapter(self, parent: "JiuWenSwarmDeepAdapter") -> None:
        """Wire this session-scoped adapter back to its channel parent."""
        self._session_parent_adapter = parent

    def ensure_sessions_awaiting_tool_permission(self) -> set[str]:
        """Return the shared awaiting-permission set, creating it if needed."""
        awaiting = getattr(self, "_sessions_awaiting_tool_permission", None)
        if not isinstance(awaiting, set):
            self._sessions_awaiting_tool_permission = set()
            awaiting = self._sessions_awaiting_tool_permission
        return awaiting

    def _prepared_session_timers(self) -> dict[str, asyncio.TimerHandle]:
        """Root-only: session.prepare instances not yet used by a chat -> reclaim timer."""
        timers = getattr(self, "_prepared_unused_session_timers", None)
        if not isinstance(timers, dict):
            timers = self._prepared_unused_session_timers = {}
        return timers

    def _prepared_session_tasks(self) -> set[asyncio.Task]:
        tasks = getattr(self, "_prepared_session_background_tasks", None)
        if not isinstance(tasks, set):
            tasks = self._prepared_session_background_tasks = set()
        return tasks

    def _spawn_prepared_session_task(self, coro: Any, name: str) -> None:
        task = asyncio.create_task(coro, name=name)
        tasks = self._prepared_session_tasks()
        tasks.add(task)
        task.add_done_callback(tasks.discard)

    def _schedule_prepared_session_reclaim(self, sid: str, delay: float) -> None:
        timers = self._prepared_session_timers()
        previous = timers.get(sid)
        if previous is not None:
            previous.cancel()
        timers[sid] = asyncio.get_running_loop().call_later(
            delay, self._on_prepared_session_expired, sid,
        )

    def _mark_prepared_session_unused(self, sid: str) -> None:
        self._schedule_prepared_session_reclaim(sid, self.PREPARED_SESSION_UNUSED_TTL_SEC)

    def _forget_prepared_session(self, sid: str) -> bool:
        handle = self._prepared_session_timers().pop(sid, None)
        if handle is not None:
            handle.cancel()
        return handle is not None

    def is_prepared_session_unused(self, session_id: str | None) -> bool:
        return _session_adapter_key(session_id) in self._prepared_session_timers()

    def _on_prepared_session_expired(self, sid: str) -> None:
        # 登记保留到回收成功：守卫不满足就重试，期间被对话取用仍按首次取用记命中结果。
        if sid not in self._prepared_session_timers():
            return
        self._spawn_prepared_session_task(
            self._reclaim_unused_prepared_session(sid),
            name=f"prepared-session-reclaim-{sid}",
        )

    async def _reclaim_unused_prepared_session(self, sid: str) -> None:
        if not self.is_prepared_session_unused(sid):
            return
        adapter = self._session_adapters.get(sid)
        if adapter is None:
            self._forget_prepared_session(sid)
            return
        lock = self._session_adapter_locks.get(sid)
        lock_busy = lock is not None and (lock.locked() or _session_adapter_lock_has_waiters(lock))
        busy = (
            sid in self.ensure_sessions_awaiting_tool_permission()
            or lock_busy
            or _session_has_live_subagent_runtime(adapter, sid)
        )
        if not busy and await self.cleanup_session_adapter(sid):
            self._forget_prepared_session(sid)
            session_prepare_tracker.mark(sid, "reclaimed")
            logger.info(
                "[JiuWenSwarmDeepAdapter] unused prepared session reclaimed: session_id=%s",
                sid,
            )
            return
        if self.is_prepared_session_unused(sid):
            self._schedule_prepared_session_reclaim(sid, self.PREPARED_SESSION_RECLAIM_RETRY_SEC)

    def _prepared_reloading_sessions(self) -> set[str]:
        reloading = getattr(self, "_prepared_reloading_session_ids", None)
        if not isinstance(reloading, set):
            reloading = self._prepared_reloading_session_ids = set()
        return reloading

    def _reload_prepared_sessions_in_background(self) -> None:
        for sid in list(self._prepared_session_timers()):
            self._prepared_reloading_sessions().add(sid)
            self._spawn_prepared_session_task(
                self._reload_prepared_session(sid),
                name=f"prepared-session-reload-{sid}",
            )

    async def _reload_prepared_session(self, sid: str) -> None:
        lock = self._session_adapter_lock(sid)
        try:
            async with lock:
                adapter = self._session_adapters.get(sid)
                if adapter is None or not self.is_prepared_session_unused(sid):
                    return
                started = time.monotonic()
                await self._reload_session_adapter_if_stale(sid, adapter)
                # 后台失败不占用重试冷却：对话取用时照常再懒重载一次。
                self._session_adapter_reload_failures.pop(sid, None)
                logger.info(
                    "[JiuWenSwarmDeepAdapter] prepared session reloaded: session_id=%s "
                    "duration_ms=%.0f",
                    sid,
                    (time.monotonic() - started) * 1000,
                )
        finally:
            self._prepared_reloading_sessions().discard(sid)

    def _get_cached_session_adapter(self, session_id: str | None) -> "JiuWenSwarmDeepAdapter | None":
        adapters = getattr(self, "_session_adapters", None)
        if not isinstance(adapters, dict):
            # __new__-built adapters in unit tests do not run __init__.
            return None
        sid = _session_adapter_key(session_id)
        return adapters.get(sid)

    def _iter_session_adapters_for_reload(
        self,
        target_session_id: str | None = None,
    ) -> list[tuple[str, "JiuWenSwarmDeepAdapter"]]:
        target_sid = str(target_session_id or "").strip()
        if not target_sid:
            return list(self._session_adapters.items())
        adapter = self._session_adapters.get(_session_adapter_key(target_sid))
        if adapter is None:
            return []
        return [(_session_adapter_key(target_sid), adapter)]

    def _touch_session_adapter(self, session_id: str | None) -> None:
        self._session_adapter_last_used[_session_adapter_key(session_id)] = time.time()

    def _drop_session_adapter_cache_entry(
        self,
        session_id: str,
        *,
        remove_lock: bool = True,
        remove_runtime_state: bool = True,
    ) -> None:
        adapter = self._session_adapters.pop(session_id, None)
        if remove_lock:
            self._session_adapter_locks.pop(session_id, None)
        self._forget_prepared_session(session_id)
        self._session_adapter_last_used.pop(session_id, None)
        self._session_adapter_versions.pop(session_id, None)
        self._session_adapter_reload_failures.pop(session_id, None)
        self._session_skill_versions.pop(session_id, None)
        self._session_skill_refresh_failures.pop(session_id, None)
        clear_session_skill_state(session_id, local_only=True)
        self._forget_skill_sleep_session(session_id, adapter)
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
        self._reload_prepared_sessions_in_background()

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

    @staticmethod
    def _session_adapter_loop_mismatch(adapter: Any) -> str | None:
        """Return why a cached session child cannot serve the running loop, or None."""
        if getattr(adapter, "_event_loop_poisoned", False):
            return "cross_loop_error"
        owner = getattr(adapter, "owner_event_loop", None)
        if owner is not None and owner is not asyncio.get_running_loop():
            return "event_loop_changed"
        return None

    def _session_adapter_lock_owner_loops(
        self,
    ) -> weakref.WeakKeyDictionary[asyncio.Lock, asyncio.AbstractEventLoop]:
        owners = getattr(self, "_session_adapter_lock_loops", None)
        if owners is None:
            owners = self._session_adapter_lock_loops = weakref.WeakKeyDictionary()
        return owners

    def _parked_session_adapter_locks(
        self,
    ) -> dict[tuple[str, asyncio.AbstractEventLoop], asyncio.Lock]:
        parked = getattr(self, "_session_adapter_parked_locks", None)
        if parked is None:
            parked = self._session_adapter_parked_locks = {}
        return parked

    def _session_adapter_lock(self, sid: str) -> asyncio.Lock:
        """Lock serializing work on one session, for the running event loop.

        An asyncio.Lock only excludes coroutines of one loop, and a waiter from
        another loop makes it raise. So each loop gets its own lock per session
        and keeps getting that same one: when another loop takes over the
        session, the previous loop's lock is parked while that loop still runs,
        and handed back to it if it asks again. Every lookup of a session lock
        goes through here, so one loop never ends up with two locks for a sid.
        """
        loop = asyncio.get_running_loop()
        owners = self._session_adapter_lock_owner_loops()
        parked = self._parked_session_adapter_locks()
        lock = self._session_adapter_locks.get(sid)
        if lock is not None:
            # A lock made elsewhere belongs to the loop it is bound to, else to this one.
            owner = owners.setdefault(lock, getattr(lock, "_loop", None) or loop)
            if owner is loop:
                return lock
            if owner.is_running():
                parked[(sid, owner)] = lock
        for key in [key for key in parked if not key[1].is_running()]:
            del parked[key]
        lock = parked.pop((sid, loop), None) or asyncio.Lock()
        owners[lock] = loop
        self._session_adapter_locks[sid] = lock
        return lock

    async def _discard_session_adapter_for_loop(
        self,
        sid: str,
        adapter: Any,
        reason: str,
    ) -> None:
        """Drop a session child bound to another event loop; keep its on-disk history."""
        logger.warning(
            "[JiuWenSwarmDeepAdapter] rebuilding session adapter bound to another "
            "event loop: session_id=%s reason=%s",
            sid,
            reason,
        )
        # Its tasks and futures belong to the owner loop. While that loop still
        # runs (another thread), clean up there so its background tasks really
        # stop; once it is closed, only a partial cleanup here is possible.
        # The timeout keeps a stuck owner loop from stalling this request. Any
        # failure, scheduling included (the owner loop may close in between),
        # only ends the cleanup: the cache entry is dropped either way.
        owner = getattr(adapter, "owner_event_loop", None)
        cleanup = None
        scheduled = False
        try:
            cleanup = adapter.cleanup()
            waitable = cleanup
            if _loop_running_elsewhere(owner):
                waitable = asyncio.wrap_future(
                    asyncio.run_coroutine_threadsafe(cleanup, owner)
                )
            scheduled = True
            await asyncio.wait_for(
                waitable,
                timeout=self.SESSION_ADAPTER_LOOP_REBUILD_CLEANUP_TIMEOUT_SEC,
            )
        except Exception as exc:  # noqa: BLE001 - best effort; the child is dropped either way
            if not scheduled and asyncio.iscoroutine(cleanup):
                cleanup.close()
            logger.warning(
                "[JiuWenSwarmDeepAdapter] cleanup of cross-loop session adapter "
                "incomplete: session_id=%s error=%r",
                sid,
                exc,
            )
        finally:
            self._drop_session_adapter_cache_entry(
                sid,
                remove_lock=False,
                remove_runtime_state=False,
            )

    def bump_skill_enabled_version(self) -> int | None:
        """Mark session SkillUseRail allow-lists stale after workspace skill changes.

        Root adapters own the stamp. Session-scoped children forward to the parent
        so in-session install tools and facade RPCs share one counter per tenant.

        Returns:
            The new root stamp after a successful bump, or ``None`` when the
            bump is a no-op (kill switch / non-prebuilt / missing parent).
        """
        if self._is_session_scoped_adapter:
            parent = getattr(self, "_session_parent_adapter", None)
            if parent is not None:
                return parent.bump_skill_enabled_version()
            return None
        if not _skill_session_lazy_refresh_enabled():
            return None
        if not is_skill_prebuilt_tenant(self._agent_id, self._service_id):
            return None
        self._skill_enabled_version += 1
        logger.info(
            "[JiuWenSwarmDeepAdapter] skill enabled version bumped to %s "
            "(live_sessions=%s)",
            self._skill_enabled_version,
            len(self._session_adapters),
        )
        return self._skill_enabled_version

    async def _on_installed_skills_changed(self) -> None:
        """SkillToolkit callback after a successful ledger install/uninstall.

        Bump the root stamp *before* awaiting refresh so a concurrent install
        during the refresh window cannot make this session mark a newer stamp
        than the allow-list it actually built. On success, stamp only
        ``version_at_bump``; if the root moved further meanwhile, the session
        stays stale and the next turn refreshes again.

        Web/facade paths already call ``bump_skill_enabled_version`` after their
        own refresh; keep bump out of ``refresh_enabled_skills_from_db`` to avoid
        double-counting there.
        """
        # Ledger already changed before this notify; claim a stamp first.
        version_at_bump = self.bump_skill_enabled_version()
        refreshed = await self.refresh_enabled_skills_from_db()
        if refreshed is False or version_at_bump is None:
            return
        if not self._is_session_scoped_adapter:
            return
        parent = getattr(self, "_session_parent_adapter", None)
        if parent is None:
            return
        parent.mark_session_skills_current(
            _session_adapter_key(self._parent_session_id),
            version_at_bump,
        )

    async def _refresh_session_skills_if_stale(
        self,
        session_id: str,
        adapter: "JiuWenSwarmDeepAdapter",
    ) -> None:
        """Rebuild a session SkillUseRail when the root skill allow-list stamp moved.

        Called at turn boundaries for an already-cached session adapter. New
        sessions rebuild from the ledger in ``create_instance`` and only need
        version bookkeeping (see ``mark_session_skills_current``).
        """
        if self._is_session_scoped_adapter:
            return
        if not _skill_session_lazy_refresh_enabled():
            return
        if not is_skill_prebuilt_tenant(self._agent_id, self._service_id):
            return
        current_version = self._skill_enabled_version
        if self._session_skill_versions.get(session_id, 0) >= current_version:
            return
        failed = self._session_skill_refresh_failures.get(session_id)
        if failed is not None:
            failed_version, failed_at = failed
            if (
                failed_version == current_version
                and time.monotonic() - failed_at
                < self.SESSION_ADAPTER_RELOAD_RETRY_INTERVAL_SEC
            ):
                logger.debug(
                    "[JiuWenSwarmDeepAdapter] lazy session skill refresh retry suppressed: "
                    "session_id=%s version=%s",
                    session_id,
                    current_version,
                )
                return
        try:
            refreshed = await adapter.refresh_enabled_skills_from_db()
        except Exception as exc:
            logger.warning(
                "[JiuWenSwarmDeepAdapter] lazy session skill refresh failed: "
                "session_id=%s error=%s",
                session_id,
                exc,
            )
            self._session_skill_refresh_failures[session_id] = (
                current_version,
                time.monotonic(),
            )
            return
        if refreshed is False:
            self._session_skill_refresh_failures[session_id] = (
                current_version,
                time.monotonic(),
            )
            return
        self.mark_session_skills_current(session_id, current_version)

    def mark_session_skills_current(
        self,
        session_id: str,
        version: int | None = None,
    ) -> None:
        """Record that ``session_id`` matches the root skill allow-list stamp.

        Public so session-scoped children can stamp currency on the parent root
        after an in-session install refresh (same pattern as
        ``bump_skill_enabled_version``).
        """
        if self._is_session_scoped_adapter:
            return
        current = self._skill_enabled_version if version is None else version
        self._session_skill_versions[session_id] = current
        self._session_skill_refresh_failures.pop(session_id, None)

    async def _push_skill_refresh_to_bound_session(
        self,
        request: AgentRequest | None,
    ) -> None:
        """Refresh the session adapter bound to an install/uninstall request now.

        Web/facade skill installs land on the root adapter; the bound session's
        SkillUseRail allow-list otherwise only catches up at its next turn
        boundary (``_refresh_session_skills_if_stale``), so a same-turn
        ``skill_tool`` call fails with ``Skill not found``. When the request
        carries a session id that maps to a live session adapter here, run the
        same lazy refresh immediately under the session lock; failures fall
        back to the lazy next-turn semantics (a failed refresh records the
        shared 30s retry-suppression stamp, so the immediately following
        boundary retry may be suppressed) and other sessions are untouched.
        A session cleaned up while this push waits on the lock has its
        orphaned lock entry dropped so ``has_session_runtime`` stays truthful.
        """
        session_id = str(getattr(request, "session_id", None) or "").strip()
        if not session_id:
            return
        sid = _session_adapter_key(session_id)
        if sid not in self._session_adapters:
            # Synthetic facade sessions (bff-*) never create a session adapter
            # on this root; keep the lazy next-turn behavior for them.
            return
        lock = self._session_adapter_lock(sid)
        try:
            adapter = None
            async with lock:
                adapter = self._session_adapters.get(sid)
                if adapter is not None:
                    await self._refresh_session_skills_if_stale(sid, adapter)
            if adapter is None:
                # The session was cleaned up while this push waited on the lock;
                # drop the orphaned lock entry (same idle discipline as
                # ``cleanup_session_adapter``) so ``has_session_runtime`` stops
                # reporting runtime for a session that no longer exists.
                if self._is_session_lock_idle(sid, lock):
                    self._session_adapter_locks.pop(sid, None)
        except Exception as exc:  # noqa: BLE001 — push 失败回退下一轮 lazy 追平
            logger.warning(
                "[JiuWenSwarmDeepAdapter] same-turn skill refresh push failed "
                "(fallback to lazy next-turn refresh): session_id=%s error=%s",
                sid,
                exc,
            )

    async def _evict_idle_session_adapters(self) -> int:
        if self._is_session_scoped_adapter:
            return 0

        now = time.time()
        evicted = 0
        for sid in list(self._session_adapters):
            if evicted >= self.SESSION_ADAPTER_EVICT_BATCH_SIZE:
                break
            adapter = self._session_adapters.get(sid)
            checkpoint_uncertain = bool(
                getattr(adapter, "_deepresearch_rewrite_tx_uncertain", False)
            )
            if sid in self._sessions_awaiting_tool_permission:
                continue
            last_used = self._session_adapter_last_used.get(sid, 0.0)
            if (
                not checkpoint_uncertain
                and now - last_used < self.SESSION_ADAPTER_IDLE_TTL_SEC
            ):
                continue
            lock = self._session_adapter_locks.get(sid)
            if lock is not None and (
                lock.locked() or _session_adapter_lock_has_waiters(lock)
            ):
                continue
            # Persistent subagents stay until an explicit close. Idle TTL must
            # not cancel_all them. Session delete / hot-reload / process exit
            # still use cleanup_session_adapter.
            if adapter is not None and _session_has_live_subagent_runtime(
                adapter, sid
            ):
                continue
            if await self.cleanup_session_adapter(sid):
                evicted += 1
        return evicted

    async def cleanup_session_adapter(self, session_id: str | None) -> bool:
        """Release an idle session-scoped adapter without deleting session history."""
        sid = _session_adapter_key(session_id)
        if self._is_session_scoped_adapter:
            if _session_adapter_key(self._parent_session_id) != sid:
                return False
            if self.is_session_active(sid) or self.is_deep_agent_executing_for_session(sid):
                return False
            await self.release_subagent_runtime_for_session(
                sid,
                reason="session_adapter_cleanup",
            )
            await self.cleanup()
            return True

        lock = (
            self._session_adapter_lock(sid)
            if sid in self._session_adapter_locks
            else None
        )
        if lock is not None and (
            lock.locked() or _session_adapter_lock_has_waiters(lock)
        ):
            async with lock:
                pass
            # A request that was creating/reloading this child may be about to mark it active.
            return False

        lock = self._session_adapter_lock(sid)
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
                    release_fn = getattr(
                        adapter, "release_subagent_runtime_for_session", None
                    )
                    if callable(release_fn):
                        await release_fn(
                            sid,
                            reason="session_adapter_cleanup",
                        )
                    await adapter.cleanup()
                except Exception as exc:
                    logger.warning(
                        "[JiuWenSwarmDeepAdapter] session adapter cleanup failed: session_id=%s error=%s",
                        sid,
                        exc,
                    )
                    return False
                self.clear_session_awaiting_tool_permission(sid)
                self._drop_session_adapter_cache_entry(sid, remove_lock=False)
                remove_lock_after_release = True
                cleaned = True
        if remove_lock_after_release and self._is_session_lock_idle(sid, lock):
            self._session_adapter_locks.pop(sid, None)
        if cleaned:
            logger.info("[JiuWenSwarmDeepAdapter] session scoped DeepAgent removed: session_id=%s", sid)
        return cleaned


    async def release_subagent_runtime_for_session(
        self,
        session_id: str | None,
        *,
        reason: str = "session_deleted",
    ) -> None:
        """Cancel cached subagents and flush persistence for one parent session."""
        sid = _session_adapter_key(session_id)
        if not sid:
            return
        clear_subagent_progress_batch(sid)
        if not self._is_session_scoped_adapter:
            child = self._session_adapters.get(sid)
            if child is not None and child is not self:
                await child.release_subagent_runtime_for_session(sid, reason=reason)
                return
        deep_agent = self._instance
        if deep_agent is None:
            return
        try:
            from openjiuwen.harness.tools.subagent import release_subagent_control

            await release_subagent_control(deep_agent, sid, reason=reason)
        except Exception as exc:
            logger.warning(
                "[JiuWenSwarmDeepAdapter] release_subagent_runtime failed: session_id=%s error=%s",
                sid,
                exc,
            )

    def _is_session_lock_idle(self, sid: str, lock: asyncio.Lock) -> bool:
        """Check whether the session lock is the current one and has no active holders or waiters."""
        return (
            self._session_adapter_locks.get(sid) is lock
            and not lock.locked()
            and not _session_adapter_lock_has_waiters(lock)
        )


    async def _get_or_create_session_adapter(
        self,
        session_id: str | None,
        *,
        request: AgentRequest | None = None,
        history_before_request_id: str | None = None,
    ) -> "JiuWenSwarmDeepAdapter":
        """Return the session-owned adapter, creating and initializing it once."""
        if self._is_session_scoped_adapter:
            self._touch_session_adapter(session_id)
            return self

        sid = _session_adapter_key(session_id)
        lock = self._session_adapter_lock(sid)
        lock_requested_at = time.monotonic()
        background_reloading = sid in self._prepared_reloading_sessions()
        async with lock:
            existing = self._session_adapters.get(sid)
            if existing is not None:
                loop_mismatch = self._session_adapter_loop_mismatch(existing)
                if loop_mismatch is not None:
                    await self._discard_session_adapter_for_loop(
                        sid, existing, loop_mismatch
                    )
                    existing = None
            requested_resource_id = _enterprise_resource_id_from_request(request)
            existing_resource_id = str(
                getattr(existing, "_enterprise_config_resource_id", None) or ""
            ).strip()
            enterprise_resource_changed = bool(
                requested_resource_id
                and existing_resource_id != requested_resource_id
            )
            if (
                existing is not None
                and is_enterprise()
                and enterprise_resource_changed
            ):
                logger.info(
                    "[JiuWenSwarmDeepAdapter] rebuilding session adapter for enterprise "
                    "identity: session_id=%s previous_resource_id=%s resource_id=%s",
                    sid,
                    existing_resource_id or "<unbound>",
                    requested_resource_id,
                )
                await existing.cleanup()
                self._drop_session_adapter_cache_entry(
                    sid,
                    remove_lock=False,
                    remove_runtime_state=False,
                )
                existing = None
            if existing is not None:
                # 准备实例第一次被取用即转为普通会话实例，作废未使用回收。
                was_prepared = self._forget_prepared_session(sid)
                stale = (
                    self._session_adapter_versions.get(sid, 0)
                    < self._session_adapter_config_version
                )
                await self._reload_session_adapter_if_stale(sid, existing)
                await self._refresh_session_skills_if_stale(sid, existing)
                self._touch_session_adapter(sid)
                # 别的请求先取用过时只作废回收；命中结果留给第一条对话来记。
                if _is_prepare_tracked_chat(request) and (
                    was_prepared or session_prepare_tracker.is_built(sid)
                ):
                    _log_prepared_session_result(
                        sid,
                        rid=getattr(request, "request_id", None),
                        reloaded=background_reloading or stale,
                        wait_ms=(time.monotonic() - lock_requested_at) * 1000,
                    )
                return existing

            # Capture before create_instance awaits: a concurrent install may bump
            # the root stamp while this session still builds SkillUseRail from the
            # pre-bump ledger. Marking with the post-await stamp would sticky-skip
            # lazy refresh; recording the create-time stamp self-heals on next turn.
            version_at_create = self._skill_enabled_version
            adapter = self._new_session_scoped_adapter(
                sid,
                thread_id=(getattr(request, "thread_id", None) if request is not None else None),
            )
            config = (
                dict(self._session_instance_config)
                if isinstance(self._session_instance_config, dict)
                else {}
            )
            # 企业版：把当前请求带进 create_instance，才能按 bot_id 加载模型模板。
            if request is not None:
                config["request"] = request
            create_started_at = time.monotonic()
            rid = getattr(request, "request_id", None)
            source = getattr(getattr(request, "req_method", None), "value", None)
            try:
                await adapter.create_instance(
                    config if config else None,
                    mode=self._session_instance_mode,
                    sub_mode=self._session_instance_sub_mode,
                    config_base=self._config_base_cache,
                )
                instance_ready_at = time.monotonic()

                await adapter.start_interaction(session_id=sid)
            except (Exception, asyncio.CancelledError) as exc:
                emit_timing(
                    "agent.session.startup", (time.monotonic() - create_started_at) * 1000,
                    status="cancelled" if isinstance(exc, asyncio.CancelledError) else "error",
                    sid=sid, rid=rid, source=source, mode=self._session_instance_mode,
                )
                raise
            interaction_ready_at = time.monotonic()

            adapter.owner_event_loop = asyncio.get_running_loop()
            self._session_adapters[sid] = adapter
            # A brand-new session adapter is created from ``_session_instance_config``
            # (which may predate the latest global reload). If a global reload left a
            # pending ``config_base``, apply it now so the new session reflects the
            # same configuration as already-existing sessions that reload lazily.
            # ``_reload_session_adapter_if_stale`` owns the version bookkeeping
            # (including the no-pending case, where it silently catches up).
            await self._reload_session_adapter_if_stale(sid, adapter)
            # New session already rebuilt SkillUseRail from the ledger seen at
            # create time; stamp that version (not the possibly-bumped current).
            self.mark_session_skills_current(sid, version_at_create)
            # 服务重启 / adapter 被驱逐后重建时，context_engine 内存池为空，
            # 而 chat.send 主路径不会回灌磁盘 history.jsonl——继续历史会话时
            # 模型将拿到空上下文。这里在新建 adapter 后从磁盘恢复上下文
            # （全新会话磁盘无历史，warmup 内部会静默跳过）。
            startup_status = "ok"
            try:
                from jiuwenswarm.agents.harness.common.session_ops_service import (
                    warmup_session_context,
                )

                await warmup_session_context(
                    deep_agent=getattr(adapter, "_instance", None),
                    session_id=sid,
                    history_before_request_id=history_before_request_id,
                )
            except Exception as exc:
                startup_status = "degraded"
                logger.warning(
                    "[JiuWenSwarmDeepAdapter] session context warmup failed: "
                    "session_id=%s error=%s",
                    sid,
                    exc,
                )
            self._touch_session_adapter(sid)
            create_instance_ms = (instance_ready_at - create_started_at) * 1000
            start_interaction_ms = (interaction_ready_at - instance_ready_at) * 1000
            total_ms = (time.monotonic() - create_started_at) * 1000
            # Cold-start cost of a session's first turn, split so a slow one can
            # be attributed to agent assembly vs. interaction startup.
            server_logger.info(
                "[AgentServer] session adapter created: session_id=%s create_instance_ms=%.1f"
                " start_interaction_ms=%.1f total_ms=%.1f",
                sid,
                create_instance_ms,
                start_interaction_ms,
                total_ms,
            )
            emit_timing(
                "agent.session.startup", total_ms, status=startup_status,
                sid=sid, rid=rid, source=source, mode=self._session_instance_mode,
                create_instance_ms=round(create_instance_ms, 1),
                start_interaction_ms=round(start_interaction_ms, 1),
            )
            if _is_prepare_tracked_chat(request):
                logger.info(
                    "[session.prepare] chat result=miss reason=%s session_id=%s",
                    session_prepare_tracker.miss_reason(session_prepare_tracker.take(sid)),
                    sid,
                )
            return adapter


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
        sid = _resolve_interrupt_session_id(session_id)
        self._active_session_ids[sid] += 1

    def _unmark_session_active(self, session_id: str, *, cleanup_rail: bool = True) -> None:
        """Decrement the active-task count for *session_id*; remove when zero.

        When the count drops to zero, optionally cleans up per-session rail state.
        Skip ``cleanup_rail`` when the stream consumer was cancelled but AgentServer
        work may still be winding down — ``process_interrupt`` owns teardown then.
        """
        sid = _resolve_interrupt_session_id(session_id)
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
                            sid,
                            exc,
                        )
        else:
            self._active_session_ids[sid] = count - 1

    def _is_session_active(self, session_id: str) -> bool:
        """Return True if at least one task is running for *session_id*."""
        sid = _resolve_interrupt_session_id(session_id)
        if self._active_session_ids.get(sid, 0) > 0:
            return True
        return self._session_has_registered_tasks(sid)

    def is_session_active(self, session_id: str) -> bool:
        return self._is_session_active(session_id)

    def set_working_checker(self, checker: Callable[[], bool] | None) -> None:
        """Inject callable returning whether this facade/session has in-flight work."""
        self._working_checker = checker

    def _adapter_is_working(self) -> bool:
        if self._working_checker is not None:
            try:
                return bool(self._working_checker())
            except Exception:
                return False
        if self._is_session_scoped_adapter:
            sid = self._parent_session_id
            return bool(sid and self._is_session_active(sid))
        return bool(self._active_session_ids) or any(
            self._session_has_registered_tasks(sid)
            for sid in list(self._session_adapters)
        )

    def _bind_request_env_overlay(
        self,
        env_overrides: dict[str, Any] | None = None,
    ) -> tuple[Any, Any, Any]:
        """Seal Track-B reads for the current request (formula B tip ± extras)."""
        from jiuwenswarm.server.runtime.tenant_context import bind_workspace_key

        service_id = getattr(self, "_env_service_id", "default")
        agent_id = getattr(self, "_env_agent_id", "default")
        workspace_key = getattr(self, "_workspace_key", "default")
        ns_token = bind_agent_env_ns(service_id, agent_id)
        wk_token = bind_workspace_key(workspace_key)
        overlay = build_effective_env_overlay(
            env_overrides,
            service_id=service_id,
            agent_id=agent_id,
        )
        overlay_token = bind_task_env_overlay(overlay)
        # Pin browser runtime generation after tip/ns bind so this request keeps
        # the credential generation captured at start across mid-request reloads.
        try:
            from jiuwenswarm.agents.harness.common.tools.browser_tools import (
                pin_browser_runtime_generation,
            )

            self._chat_browser_runtime_pin = pin_browser_runtime_generation(
                service_id=service_id,
                agent_id=agent_id,
            )
        except Exception:
            self._chat_browser_runtime_pin = None
            logger.exception(
                "[JiuWenSwarmDeepAdapter] pin browser runtime generation failed"
            )
        # Model objects are cached per adapter and outlive cloud credential
        # rotation; re-point their MaaS Authorization snapshot at the live
        # tenant tip before this request runs. No-op for non-MaaS models.
        try:
            refresh_model_credential_snapshot(
                getattr(self, "_model_cache", {}).values(),
                service_id=service_id,
                agent_id=agent_id,
            )
        except Exception:
            logger.warning(
                "[JiuWenSwarmDeepAdapter] model credential snapshot refresh failed",
                exc_info=True,
            )
        return ns_token, overlay_token, wk_token

    def _reset_request_env_bindings(
        self,
        ns_token: Any,
        overlay_token: Any,
        wk_token: Any = None,
    ) -> None:
        pin = getattr(self, "_chat_browser_runtime_pin", None)
        if pin is not None:
            try:
                from jiuwenswarm.agents.harness.common.tools.browser_tools import (
                    reset_browser_runtime_generation,
                )

                reset_browser_runtime_generation(pin)
            except Exception:
                logger.exception(
                    "[JiuWenSwarmDeepAdapter] reset browser runtime generation failed"
                )
            self._chat_browser_runtime_pin = None
        from jiuwenswarm.server.runtime.tenant_context import reset_workspace_key

        if overlay_token is not None:
            reset_task_env_overlay(overlay_token)
        if ns_token is not None:
            reset_agent_env_ns(ns_token)
        if wk_token is not None:
            reset_workspace_key(wk_token)

    async def _maybe_apply_pending_reload(self) -> ReloadResult | None:
        pending_reload = getattr(self, "_pending_reload", None)
        if pending_reload is None or self._adapter_is_working():
            return None
        async with self._reload_lock:
            pending = getattr(self, "_pending_reload", None)
            if pending is None or self._adapter_is_working():
                return None
            config_base, env_overrides = pending
            try:
                result = await self.reload_agent_config(
                    config_base,
                    env_overrides,
                    _force_apply=True,
                )
            except Exception:
                if self._pending_reload is None:
                    self._pending_reload = pending
                raise
            if result.applied:
                self._pending_reload = None
                promote_staged_env()
            return result

    def queue_pending_reload(
        self,
        config_base: dict[str, Any] | None,
        env_overrides: dict[str, Any] | None,
    ) -> None:
        """Defer a config reload until this adapter is idle."""
        self._pending_reload = (config_base, env_overrides)


    async def apply_pending_reload_if_idle(self) -> ReloadResult | None:
        """Apply deferred reload when harness has verified no inflight work.

        Unlike ``_maybe_apply_pending_reload``, does not consult ``working_checker``
        (caller already verified idle). Also drains pending on session children.
        """
        applied_any = False
        deferred_any = False
        if self._pending_reload is not None:
            async with self._reload_lock:
                pending = self._pending_reload
                if pending is not None:
                    config_base, env_overrides = pending
                    try:
                        result = await self.reload_agent_config(
                            config_base,
                            env_overrides,
                            _force_apply=True,
                        )
                    except Exception:
                        if self._pending_reload is None:
                            self._pending_reload = pending
                        raise
                    if result.applied:
                        self._pending_reload = None
                        applied_any = True
                    elif result.deferred:
                        deferred_any = True

        if not self._is_session_scoped_adapter:
            for session_id, adapter in list(self._session_adapters.items()):
                apply_fn = getattr(adapter, "apply_pending_reload_if_idle", None)
                if not callable(apply_fn):
                    continue
                try:
                    child_result = await apply_fn()
                except Exception:
                    logger.exception(
                        "[JiuWenSwarmDeepAdapter] child pending reload failed: session=%s",
                        session_id,
                    )
                    continue
                if isinstance(child_result, ReloadResult):
                    if child_result.applied:
                        applied_any = True
                    elif child_result.deferred:
                        deferred_any = True

        if applied_any:
            promote_staged_env()
            return ReloadResult(applied=True)
        if deferred_any:
            return ReloadResult(deferred=True)
        return None

    def mark_session_awaiting_tool_permission(self, session_id: str) -> None:
        """Pin a paused tool-approval session on the channel parent adapter."""
        sid = _session_adapter_key(session_id)
        if not sid or sid == "default":
            return
        parent = self
        if self._is_session_scoped_adapter:
            parent = self._session_parent_adapter or self
        awaiting = parent.ensure_sessions_awaiting_tool_permission()
        awaiting.add(sid)
        touch = getattr(parent, "_touch_session_adapter", None)
        if callable(touch):
            touch(sid)

    def clear_session_awaiting_tool_permission(self, session_id: str) -> None:
        sid = _session_adapter_key(session_id)
        parent = self._session_parent_adapter if self._is_session_scoped_adapter else self
        if parent is None:
            parent = self
        awaiting = getattr(parent, "_sessions_awaiting_tool_permission", None)
        if isinstance(awaiting, set):
            awaiting.discard(sid)

    def _clear_hitl_awaiting_if_interrupt_gone(self, session_id: str) -> None:
        """HITL 审批续跑收尾：interrupt 已消费则解除 pin，允许空闲驱逐。

        仍持有 live interrupt（含多工具连续审批中）时不清理。
        """
        sid = str(session_id or "").strip()
        if not sid:
            return
        if self._read_session_interrupt_state() is not None:
            return
        self.clear_session_awaiting_tool_permission(sid)

    def has_session_runtime(self, session_id: str | None = None) -> bool:
        """Return whether this adapter still owns session runtime."""
        if session_id is not None:
            sid = _session_adapter_key(session_id)
            if self._is_session_scoped_adapter:
                return _session_adapter_key(self._parent_session_id) == sid
            if sid in self._sessions_awaiting_tool_permission:
                return True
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
        return _resolve_interrupt_session_id(loop_sid)

    async def _drop_pending_pure_ask_user_round(
        self,
        session_id: str | None,
    ) -> bool:
        """Drop a superseded pure ask_user round without leaving an open tool call.

        供 interrupt(cancel/supplement) 共用。cancel_round 只中止"正在跑的 attempt"，
        不动暂停在 ask_user interrupt 上的 round ownership（故 cancelled=False）；
        若不显式 discard，残留的 _loop_session.INTERRUPTION_KEY 会让下一条
        chat.send 被当 resume 输入塞进 rail.resolve_interrupt，非 dict 的自由文本
        （如"再改改"）parse 失败被当 skip 了结 → 不弹卡直接重生成（Bug2）。
        """
        instance = getattr(self, "_instance", None)
        loop_session = getattr(instance, "_loop_session", None)
        loop_sid = self._deep_agent_loop_session_id()
        target_sid = _resolve_interrupt_session_id(session_id)
        if loop_session is None or loop_sid != target_sid:
            return False

        try:
            state = loop_session.get_state(INTERRUPTION_KEY)
            interrupted_tools = getattr(state, "interrupted_tools", None)
            if not isinstance(interrupted_tools, dict) or not interrupted_tools:
                return False
            if any(
                getattr(getattr(entry, "tool_call", None), "name", None) != "ask_user"
                for entry in interrupted_tools.values()
            ):
                return False

            ai_message = getattr(state, "ai_message", None)
            pending_calls = list(getattr(ai_message, "tool_calls", None) or [])
            if not pending_calls or any(
                getattr(tool_call, "name", None) != "ask_user"
                for tool_call in pending_calls
            ):
                return False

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
            if last_signature != pending_signature:
                return False

            context.pop_messages(1, with_history=True)
            loop_session.update_state({INTERRUPTION_KEY: None})
            try:
                # 显式传 card：loop_session（真实 Session）无公开 card 属性，
                # 隐式提取恒为 None 会退回 DeepAgent 键 fallback，清不到隔离键。
                from jiuwenswarm.server.runtime.skill_turbo.resume_context import (
                    ResumeContextManager,
                )

                _card = getattr(getattr(self, "_instance", None), "card", None)
                await ResumeContextManager(
                    loop_session, card=_card
                ).clear()
            except Exception:
                logger.debug(
                    "[JiuWenSwarmDeepAdapter] clear skill_turbo resume ctx failed",
                    exc_info=True,
                )
            await context_engine.save_contexts(loop_session)
        except Exception:
            # warning（非 debug）：drop 失败时 Bug2 会原样复发（下条消息被当 resume
            # 重生成），线上 info 级别须留异常栈可查；对齐 _clear_pending_skill_turbo_hitl
            # 清理失败的 warning 级别（见本类同结构 except）。
            logger.warning(
                "[JiuWenSwarmDeepAdapter] interrupt(cancel/supplement): failed to inspect "
                "pending pure ask_user round session=%s",
                target_sid,
                exc_info=True,
            )
            return False

        logger.info(
            "[JiuWenSwarmDeepAdapter] interrupt(cancel/supplement): cleared pending "
            "pure ask_user round session=%s",
            target_sid,
        )
        return True

    async def _clear_pending_skill_turbo_hitl(self, session_id: str | None) -> bool:
        """cancel/supplement 的 SkillTurbo HITL 终止语义：清掉 pending 的断点状态。

        中断（cancel）只杀 round 不清状态时，残留的 ``ToolInterruptionState`` 会让
        ``react_agent._inner_invoke`` 把下一条纯文本消息当 resume 输入重放
        ``skill_acceleration_exec``（问题 2：rail 无法解析 → re-interrupt 同 tcid
        重发问卷被前端 dedup 吞卡 → UI 卡死）。本方法在 cancel/supplement 时：

        1. 校验 loop session 匹配目标 session 且 pending interrupt 含
           ``skill_acceleration_exec``；
        2. 从上下文尾部弹掉待回答的 tool_call（不留悬挂调用）；
        3. 清空 ``INTERRUPTION_KEY``——下一条消息进入全新 invocation 做意图判断，
           由 LLM 决定 skillTurbo（全新任务）还是非 skillTurbo（基于产物继续）；
        4. 经 ``{card.id}__skill_turbo`` 隔离键清 ``__skill_turbo_resume_ctx__``
           （loop_session 命中的是 DeepAgent 键，清不到）；
        5. ``__skill_turbo_node_artifacts__`` 保留——供 executor 的
           plan_code_hash 匹配（resume 重放继承同 hash 产物，fresh 清盘）。

        Returns:
            True 表示找到并清掉了 skill_acceleration_exec 的 pending 状态。
        """
        instance = getattr(self, "_instance", None)
        loop_session = getattr(instance, "_loop_session", None)
        loop_sid = self._deep_agent_loop_session_id()
        target_sid = _resolve_interrupt_session_id(session_id)
        if loop_session is None or loop_sid != target_sid:
            return False

        try:
            state = loop_session.get_state(INTERRUPTION_KEY)
            interrupted_tools = getattr(state, "interrupted_tools", None)
            if not isinstance(interrupted_tools, dict) or not interrupted_tools:
                return False
            if not any(
                getattr(getattr(entry, "tool_call", None), "name", None)
                == "skill_acceleration_exec"
                for entry in interrupted_tools.values()
            ):
                return False

            ai_message = getattr(state, "ai_message", None)
            pending_calls = list(getattr(ai_message, "tool_calls", None) or [])
            if not pending_calls:
                return False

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
            if last_signature == pending_signature:
                # 上下文尾部仍是该未完成 tool_call：弹出，不留悬挂调用
                context.pop_messages(1, with_history=True)
            loop_session.update_state({INTERRUPTION_KEY: None})
            await self._clear_skill_turbo_resume_ctx_via_isolated_session(target_sid)
            if context_engine is not None:
                await context_engine.save_contexts(loop_session)
            # 强制落盘（须在 save_contexts 之后），防 post_run 幂等导致清除不持久化
            if callable(getattr(loop_session, "commit", None)):
                await loop_session.commit()
        except Exception:
            logger.warning(
                "[JiuWenSwarmDeepAdapter] interrupt: failed to clear pending "
                "skill_turbo HITL state session=%s",
                target_sid,
                exc_info=True,
            )
            return False

        logger.info(
            "[JiuWenSwarmDeepAdapter] interrupt: cleared pending skill_turbo "
            "HITL state (interrupt cleared, artifacts kept) session=%s",
            target_sid,
        )
        return True

    async def _clear_skill_turbo_resume_ctx_via_isolated_session(
        self, session_id: str
    ) -> None:
        """经 ``{card.id}__skill_turbo`` 隔离键清除 ``__skill_turbo_resume_ctx__``。

        薄委托至 ResumeContextManager.clear（isolated 通道强制落盘已内置于 manager）。
        方法名保留：守护测试 mock 该方法名，不得删除。
        """
        card = getattr(getattr(self, "_instance", None), "card", None)
        if card is None:
            logger.warning(
                "[JiuWenSwarmDeepAdapter] skill_turbo resume ctx clear skipped: "
                "card is None session_id=%s (stale resume_ctx may trigger task rerun)",
                session_id,
            )
            return
        from jiuwenswarm.server.runtime.skill_turbo.resume_context import (
            ResumeContextManager,
        )

        # 按 session_id 构造 isolated clear 专用 manager（无 session 句柄）
        await ResumeContextManager.for_isolated_clear(session_id, card).clear()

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
            return _is_related_session(session_id, loop_sid)
        return False

    def is_deep_agent_executing_for_session(self, session_id: str) -> bool:
        return self._is_deep_agent_executing_for_session(session_id)

    def _is_session_live(self, session_id: str) -> bool:
        sid = _resolve_interrupt_session_id(session_id)
        return (
            self._is_session_active(sid)
            or self._is_deep_agent_executing_for_session(sid)
        )


    def _other_active_sessions(self, session_id: str) -> int:
        """Return live tasks for sessions unrelated to *session_id*."""
        normalized = _resolve_interrupt_session_id(session_id)
        candidate_sids = set(self._active_session_ids.keys())
        candidate_sids.update(getattr(self, "_session_agent_tasks", {}).keys())
        loop_sid = self._deep_agent_loop_session_id()
        if loop_sid is not None:
            candidate_sids.add(loop_sid)
        total = 0
        for sid in candidate_sids:
            if _is_related_session(normalized, sid):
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
        sid = _resolve_interrupt_session_id(session_id)
        self._session_agent_tasks.setdefault(sid, set()).add(task)

    def _unregister_session_agent_task(self, session_id: str) -> None:
        task = asyncio.current_task()
        if task is None:
            return
        sid = _resolve_interrupt_session_id(session_id)
        bucket = self._session_agent_tasks.get(sid)
        if bucket is None:
            return
        bucket.discard(task)
        if not bucket:
            self._session_agent_tasks.pop(sid, None)

    async def _cancel_session_agent_tasks(self, session_id: str) -> int:
        sid = _resolve_interrupt_session_id(session_id)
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
            resolved_config = _get_a2x_config(config_base)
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


    def _filesystem_rail_enabled_for_profile(self) -> bool:
        raw = self._instance_overrides.get("enable_filesystem_rail", True)
        return bool(raw)

    def _task_execution_rail_enabled(self) -> bool:
        """Whether TaskExecutionRail (task.start/complete/update events) is enabled.

        Defaults to False — the jiuwenswarm frontend only consumes todo.updated.
        Enable for relayclaw frontend which consumes task.start/complete/update
        lifecycle events. Set in config.yaml:

            react:
              enable_task_execution_rail: true
        """
        return bool(self._config_cache.get("enable_task_execution_rail", False))

    def _skill_include_tools_for_profile(self) -> bool:
        if self._is_acp_tool_profile(self._instance_overrides):
            return False
        return self._filesystem_rail is None


    @staticmethod
    def _resolve_prompt_language() -> str:
        """Resolve configured prompt language for builder input."""
        config_base = get_config()
        return str(config_base.get("preferred_language", "zh")).strip().lower()

    def _resolve_runtime_language(self) -> str:
        """Resolve normalized runtime language shared by rails and tools."""
        return resolve_language(self._resolve_prompt_language())

    def _resolve_model_name(self) -> str:
        """Resolve current model name from model request config."""
        if self._model_request_config and hasattr(self._model_request_config, "model_name"):
            return self._model_request_config.model_name or "unknown"
        return "unknown"

    def _resolve_usage_model_name(self) -> str:
        """Report the active main model, including request-time Auto routing."""
        react_agent = getattr(getattr(self, "_instance", None), "_react_agent", None)
        model_name = getattr(getattr(react_agent, "_config", None), "model_name", None)
        if isinstance(model_name, str) and model_name.strip():
            return model_name.strip()
        return self._resolve_model_name()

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

            mode_display = _MODE_DISPLAY_MAP.get(mode, {}).get(language, mode)

            state = {
                "model": self._resolve_model_name(),
                "available_models": get_model_names(),
                "mode": mode_display,
                "language": language,
                "channel": channel,
                "agent": self._agent_name,
                "platform": (
                    "Linux"
                    if self._remote_sandbox_os_type()
                    else f"{platform.system()} {platform.machine()}"
                ),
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
        sys_operation = self._sys_operation
        subagents: list[Any] = []
        should_add_general_purpose = False

        statusline_setup_cfg = (
            subagents_cfg.get(STATUSLINE_SETUP_AGENT_TYPE)
            if isinstance(subagents_cfg, dict)
            else None
        )
        if self._is_subagent_default_enabled(statusline_setup_cfg):
            statusline_setup_options = (
                statusline_setup_cfg if isinstance(statusline_setup_cfg, dict) else {}
            )
            subagents.append(
                build_statusline_setup_agent_config(
                    model,
                    workspace=workspace,
                    sys_operation=sys_operation,
                    language=resolved_language,
                    max_iterations=parse_int(
                        statusline_setup_options.get("max_iterations"),
                        DEFAULT_STATUSLINE_SETUP_MAX_ITERATIONS,
                    ),
                )
            )

        # Build progressive tool rail for subagents if enabled.
        subagent_rails: list[Any] | None = None
        if is_subagent_tool_lazy_load_enabled(react_cfg):
            progressive_rail = build_progressive_tool_rail_from_config(
                react_cfg,
                language=resolved_language,
                profile="subagent",
                agent_id=self._tool_owner_id(),
                agent_card_id=self._tool_owner_id(),
            )
            if progressive_rail is not None:
                subagent_rails = [progressive_rail]

        if isinstance(subagents_cfg, dict):
            general_agent_cfg = subagents_cfg.get("general_agent")
            if self._is_subagent_enabled(general_agent_cfg):
                should_add_general_purpose = True

            research_agent_cfg = subagents_cfg.get("research_agent")
            if self._is_subagent_enabled(research_agent_cfg):
                from jiuwenswarm.agents.harness.common.tools.web_search.content_cache import (
                    get_agent_cache_registry,
                )

                subagents.append(
                    build_research_agent_config(
                        model,
                        workspace=workspace,
                        sys_operation=sys_operation,
                        language=resolved_language,
                        max_iterations=parse_int(
                            research_agent_cfg.get("max_iterations"),
                            react_cfg.get("max_iterations", 15),
                        ),
                        rails=subagent_rails,
                        tools=build_jiuwen_harness_named_web_tools(
                            agent_id="research_agent",
                            language=resolved_language,
                            cache=get_agent_cache_registry().get_cache_sync(
                                "research_agent",
                            ),
                        ),
                    )
                )

        browser_agent_cfg = (
            subagents_cfg.get("browser_agent") if isinstance(subagents_cfg, dict) else {}
        )

        browser_enabled = self._browser_runtime_enabled()
        if browser_enabled:
            # Publish tip driver / drop stale CDP only when this agent will
            # build a browser. Doing it for every session wipes a co-resident
            # remote CDP endpoint. Team members sync again in
            # build_swarm_browser_agent immediately before their own build.
            self._sync_browser_runtime_environment(config_base)
            browser_max_iterations = None
            if isinstance(browser_agent_cfg, dict):
                browser_max_iterations = browser_agent_cfg.get("max_iterations")
            subagents.append(
                build_browser_agent_config(
                    model,
                    workspace=workspace,
                    sys_operation=sys_operation,
                    language=resolved_language,
                    max_iterations=parse_int(
                        browser_max_iterations,
                        DEFAULT_BROWSER_AGENT_MAX_ITERATIONS,
                    ),
                    rails=subagent_rails,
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
                    sys_operation=sys_operation,
                )
            )
        except Exception:
            logger.warning(
                "[JiuWenSwarmDeepAdapter] failed to load custom agents",
                exc_info=True,
            )

        return subagents or None, should_add_general_purpose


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
        # Remote MCP connect failures may surface as CancelledError: anyio
        # TaskGroup cancel()+uncancel() the host task, and CancelledError is not
        # an Exception subclass (Python 3.8+), so the bare ``except Exception``
        # below cannot isolate it. ResourceMgr isolation that keys off
        # connect_task.cancelled() also fails after uncancel(). Catch
        # CancelledError here and use cancelling() to tell apart:
        #   - cancelling()==0 → anyio-internal cancel → skip this server
        #   - cancelling()>0  → real outer cancel (interrupt / WS drop) → re-raise
        try:
            ttl_s = self._mcp_tool_list_ttl_s()
            # SDK rejects expiry_time <= 0; ttl==0 means "every turn" via turn hook.
            expiry = ttl_s if ttl_s > 0 else None
            result = await Runner.resource_mgr.add_mcp_server(
                cfg, tag=tag, expiry_time=expiry
            )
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
        except asyncio.CancelledError:
            if is_asyncio_outer_cancellation():
                raise
            logger.warning(
                "[JiuWenSwarmDeepAdapter] MCP register cancelled (anyio internal), skip: "
                "name=%s transport=%s path=%s",
                cfg.server_name,
                cfg.client_type,
                cfg.server_path,
            )
            return False
        except Exception as exc:
            logger.warning("[JiuWenSwarmDeepAdapter] MCP server register failed: %s", exc)
            return False

    def _mcp_tool_list_ttl_s(self) -> float:
        """Seconds between enterprise MCP tool-list refreshes (0 = every turn)."""
        config = self._config_base_cache if isinstance(self._config_base_cache, dict) else None
        if config is None and isinstance(self._config_cache, dict):
            config = self._config_cache
        return resolve_mcp_tool_list_ttl_s(config)

    async def _refresh_stale_mcp_tool_lists(self) -> None:
        """Re-list remote MCP tools when TTL elapsed; invalidate rail if changed.

        Enterprise templates register tools once at add_mcp_server. Without this
        hook, mid-session tool additions on the MCP server stay invisible.
        """
        registered_ids = getattr(self, "_registered_mcp_server_ids", None)
        if not registered_ids:
            return
        try:
            changed = await refresh_registered_mcp_tool_lists(
                server_ids=sorted(registered_ids),
                ttl_s=self._mcp_tool_list_ttl_s(),
            )
        except Exception as exc:  # noqa: BLE001 — never block the user turn
            logger.warning(
                "[JiuWenSwarmDeepAdapter] MCP tool-list refresh failed: %s",
                exc,
            )
            return
        if not changed:
            return
        rail = getattr(self, "_progressive_tool_rail", None)
        invalidate = getattr(rail, "invalidate_deferred_tool_cache", None)
        if callable(invalidate):
            try:
                invalidate()
                logger.info(
                    "[JiuWenSwarmDeepAdapter] progressive tool rail cache invalidated "
                    "after MCP tool-list change"
                )
            except Exception as exc:  # noqa: BLE001
                logger.debug(
                    "[JiuWenSwarmDeepAdapter] progressive rail invalidate failed: %s",
                    exc,
                )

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


    def _is_builtin_shadowed_tool_name(self, tool_name: str) -> bool:
        """True when a non-request-scoped ability (typically a harness built-in)
        already occupies ``tool_name`` in this agent's AbilityManager."""
        if self._instance is None:
            return False
        getter = getattr(getattr(self._instance, "ability_manager", None), "get", None)
        if not callable(getter):
            return False
        try:
            existing = getter(tool_name)
        except Exception:
            return False
        if existing is None:
            return False
        existing_id = str(getattr(existing, "id", "") or "")
        # Request-scoped holders (ours from a previous request or a foreign
        # request) keep the install-time replace / fail-closed paths; only
        # built-in occupancy triggers the staging rename.
        return not is_request_scoped_mcp_tool_id(existing_id)

    def _resolve_shadow_safe_tool_name(
        self,
        server_name: str,
        tool_name: str,
        buffers: _RequestMcpToolBuffers,
    ) -> str:
        """Rename a connector tool only when its short name is shadowed.

        ``server_name_tool_name`` (LLM-safe) frees connectors such as
        doubao-search's ``web_search`` from the built-in shadow skip. The
        rename happens at staging — before any resource_mgr add — so the card
        id, allowlists, and deepresearch admission all stay consistent.
        Returns the raw name when no safe candidate exists; the install-time
        builtin-shadow skip then keeps today's semantics.
        """
        if not self._is_builtin_shadowed_tool_name(tool_name):
            return tool_name
        base = re.sub(r"[^0-9A-Za-z_]", "_", f"{server_name}_{tool_name}").strip("_")
        if not base:
            return tool_name
        for candidate in [base] + [f"{base}_{index}" for index in range(2, 21)]:
            if candidate == tool_name or candidate in buffers.seen_names:
                continue
            if self._is_builtin_shadowed_tool_name(candidate):
                continue
            logger.info(
                "[JiuWenSwarmDeepAdapter] renamed shadowed MCP connector tool: "
                "server=%s raw=%s staged=%s",
                server_name,
                tool_name,
                candidate,
            )
            return candidate
        return tool_name

    @staticmethod
    def _staged_research_tool_names(
        tool_defs: list[dict[str, Any]],
        rewrites: dict[str, str],
    ) -> list[str]:
        """Deepresearch admission compares installed names, so apply the rewrite."""
        names: list[str] = []
        for tool in tool_defs:
            raw_name = str(tool.get("name") or "").strip()
            names.append(rewrites.get(raw_name, raw_name))
        return names

    async def _append_identity_pinned_office_claw_tools(
        self,
        request: AgentRequest,
        raw_config: dict[str, Any],
        buffers: _RequestMcpToolBuffers,
        *,
        yield_to_existing: bool = False,
    ) -> str:
        params = validate_office_claw_mcp_config(raw_config)
        tool_defs = await list_office_claw_mcp_tools(params)
        _stage_request_mcp_tools(
            request, "office-claw", tool_defs, params, buffers,
            strict=True, yield_to_existing=yield_to_existing,
        )
        env = params.get("env") if isinstance(params.get("env"), dict) else {}
        return str(env.get("OFFICE_CLAW_INVOCATION_ID") or "").strip()

    async def _append_registry_mcp_server_tools(
        self,
        request: AgentRequest,
        server_names: list[str],
        buffers: _RequestMcpToolBuffers,
    ) -> str:
        """Stage registered servers from the tool cache; returns the bound invocation id."""
        registry = get_mcp_server_registry()
        runtime_params = extract_mcp_runtime_params(request.params)
        tool_scope = extract_mcp_tool_scope(request.params)
        snapshots = await registry.snapshot_for_chat(server_names)
        declaration_reader = getattr(registry, "chat_declarations", None)
        declarations = declaration_reader(server_names) if callable(declaration_reader) else {}
        policy_reader = getattr(registry, "get_server", None)
        invocation_id = ""
        # office-claw 条目先占名：之后的连接器重名时让位，不反过来挤掉系统工具。
        for name, tool_defs, params in sorted(
            snapshots, key=lambda item: not is_office_claw_entry_name(item[0]),
        ):
            declaration = declarations.get(name) or McpServerDeclaration()
            # 连接器目录按连接器 ID 查询，注册名是 <userId>:<connectorId>。
            catalog_name = name if declaration.system else name.rsplit(":", 1)[-1]
            values, skip_reason, dropped = resolve_runtime_params(
                declaration, runtime_params.get(name),
            )
            if dropped:
                logger.warning(
                    "[JiuWenSwarmDeepAdapter] undeclared MCP runtime params dropped: "
                    "request_id=%s server=%s count=%s names=%s",
                    request.request_id, name, len(dropped), dropped[:16],
                )
            if skip_reason:
                logger.warning(
                    "[JiuWenSwarmDeepAdapter] registered MCP server skipped this request: "
                    "request_id=%s server=%s reason=%s", request.request_id, name, skip_reason,
                )
                buffers.unavailable_connectors[catalog_name] = CONNECTOR_RUNTIME_PARAMS_INVALID
                continue
            scope = tool_scope.get(name)
            if scope is not None:
                tool_defs = [t for t in tool_defs if str(t.get("name") or "").strip() in scope]
                if not tool_defs:
                    buffers.unavailable_connectors[catalog_name] = CONNECTOR_NO_TOOLS
            strict = is_office_claw_entry_name(name)
            if strict:
                conflict = self._strict_mcp_entry_conflict(tool_defs, buffers)
                if conflict is not None:
                    logger.error(
                        "[JiuWenSwarmDeepAdapter] system MCP entry dropped on tool name conflict: "
                        "request_id=%s server=%s tool=%s", request.request_id, name, conflict,
                    )
                    continue
            _stage_request_mcp_tools(
                request, name, tool_defs, params, buffers, use_global_pool=True, strict=strict,
                staged_name_resolver=self._resolve_shadow_safe_tool_name,
                runtime_params=values, catalog_host=declaration.system,
                runtime_delivery=runtime_delivery(
                    declaration, values, f"{request.session_id}:{request.request_id}",
                ),
            )
            if declaration.system and not invocation_id:
                invocation_id = values.get("OFFICE_CLAW_INVOCATION_ID", "")
            if not tool_defs:
                continue
            try:
                policy = await policy_reader(name) if callable(policy_reader) else None
            except Exception:
                policy = None
            if policy and policy.get("enabled"):
                from jiuwenswarm.agents.harness.common.tools.deepresearch.mcp_search import (
                    project_search_server,
                )
                # 委托经本轮装载的工具对象调用，判定时把随请求下发的请求头一并计入。
                research_server = project_search_server(
                    name, policy["config"], deepresearch_connect_params(params, declaration, values),
                )
                if research_server:
                    buffers.research_servers.append(research_server)
                    rewrites = buffers.research_name_rewrites.get(name) or {}
                    buffers.research_tool_names[name] = (
                        self._staged_research_tool_names(tool_defs, rewrites)
                    )
        return invocation_id

    def _strict_mcp_entry_conflict(
        self, tool_defs: list[dict[str, Any]], buffers: _RequestMcpToolBuffers,
    ) -> str | None:
        """严格装载的条目不改名、不逐个跳过：有一个工具名不可用就整组不装。"""
        names = [str(tool.get("name") or "").strip() for tool in tool_defs]
        for name in names:
            unusable = not name or names.count(name) > 1
            if unusable or name in buffers.seen_names or self._is_builtin_shadowed_tool_name(name):
                return name
        return None

    async def _append_request_mcp_server_tools(
        self,
        request: AgentRequest,
        request_mcp_servers: dict[str, dict[str, Any]],
        buffers: _RequestMcpToolBuffers,
        invocation_id: str,
        *,
        skip_office_claw: bool = False,
    ) -> str:
        for server_name, server_config in request_mcp_servers.items():
            if server_name == "office-claw" and skip_office_claw:
                continue
            try:
                tool_defs, params = await list_request_mcp_server_tools(server_name, server_config)
            except Exception as exc:
                logger.warning(
                    "[JiuWenSwarmDeepAdapter] request-scoped MCP connector discovery failed: "
                    "request_id=%s server=%s error=%s", request.request_id, server_name, exc,
                )
                if server_name != "office-claw":
                    buffers.unavailable_connectors[server_name] = CONNECTOR_DISCOVERY_FAILED
                continue
            # Discovery reports failure as empty params; a legitimately empty
            # connector (e.g. every tool filtered off) still returns params.
            if server_name != "office-claw" and not tool_defs:
                buffers.unavailable_connectors[server_name] = (
                    CONNECTOR_NO_TOOLS if params else CONNECTOR_DISCOVERY_FAILED
                )
            _stage_request_mcp_tools(
                request, server_name, tool_defs, params, buffers,
                staged_name_resolver=self._resolve_shadow_safe_tool_name,
            )
            if tool_defs:
                from jiuwenswarm.agents.harness.common.tools.deepresearch.mcp_search import project_search_server
                research_server = project_search_server(server_name, server_config, params)
                if research_server:
                    buffers.research_servers.append(research_server)
                    rewrites = buffers.research_name_rewrites.get(server_name) or {}
                    buffers.research_tool_names[server_name] = (
                        self._staged_research_tool_names(tool_defs, rewrites)
                    )
            if server_name == "office-claw" and not invocation_id:
                env = params.get("env") if isinstance(params.get("env"), dict) else {}
                invocation_id = str(env.get("OFFICE_CLAW_INVOCATION_ID") or "").strip()
        return invocation_id

    def _install_staged_request_mcp_tools(self, buffers: _RequestMcpToolBuffers) -> None:
        """Install a fully discovered generation without yielding to another request."""
        # Older agent-core versions keep per-tool INFO logs without this optimization.
        logging_scope: AbstractContextManager[None]
        try:
            from openjiuwen.core.runner.resources_manager.registration_logging import batch_registration_logging
        except ModuleNotFoundError as exc:
            if exc.name != "openjiuwen.core.runner.resources_manager.registration_logging":
                raise
            logging_scope = nullcontext()
        else:
            logging_scope = batch_registration_logging()

        with logging_scope:
            for tool, strict in buffers.pending_tools:
                card = tool.card
                result = Runner.resource_mgr.add_tool(tool, tag="office-claw")
                is_ok = getattr(result, "is_ok", None)
                succeeded = bool(is_ok()) if callable(is_ok) else result is not False
                if not succeeded:
                    if strict:
                        raise RuntimeError(f"failed to register OfficeClaw MCP tool: {card.name}")
                    logger.warning("[JiuWenSwarmDeepAdapter] MCP add_tool failed: tool_id=%s", card.id)
                    continue
                # Track before installing the card so failures can roll back only our resources.
                buffers.tool_ids.append(card.id)
                buffers.tool_names.append(card.name)
                buffers.registered_tools.append(tool)
                try:
                    self._install_office_claw_ability_card(card)
                except OfficeClawMcpBuiltinNameConflict:
                    if strict:
                        raise
                    # A user connector's built-in collision skips just that tool.
                    try:
                        Runner.resource_mgr.remove_tool(card.id)
                    except Exception as exc:
                        logger.warning(
                            "[JiuWenSwarmDeepAdapter] MCP shadow-skip resource cleanup failed: "
                            "tool_id=%s error=%s", card.id, exc,
                        )
                    buffers.tool_ids.pop()
                    buffers.tool_names.pop()
                    buffers.registered_tools.pop()
                    logger.warning(
                        "[JiuWenSwarmDeepAdapter] MCP tool shadows a built-in, skipped: tool_id=%s", card.id,
                    )

    def _activate_empty_request_scoped_mcp_registration(
        self, registration: OfficeClawMcpRegistration,
    ) -> OfficeClawMcpRegistration:
        if replace_request_scoped_mcp_registration(registration, registration):
            self._active_office_claw_mcp = registration
            self._deepresearch_mcp_snapshot = None
            set_agent_office_claw_tool_ids(self._instance, ())
            self._sync_office_claw_allowlist_to_progressive_rail(None)
        logger.info("[latency] stage=2 name=mcp request_id=%s", registration.request_id)
        mark_request_stage(registration.request_id, "mcp")
        return registration

    async def _register_mcp_from_registry(
        self,
        request: AgentRequest,
        server_names: list[str],
        office_claw_config: dict[str, Any] | None = None,
        leftover_servers: dict[str, dict[str, Any]] | None = None,
        *,
        generation: OfficeClawMcpRegistration,
    ) -> OfficeClawMcpRegistration:
        return await self._register_request_mcp_tools(
            request, generation, server_names, office_claw_config, leftover_servers,
        )

    def _filter_request_mcp_servers_by_enterprise_template(
        self,
        request: AgentRequest,
        request_mcp_servers: dict[str, dict[str, Any]] | None,
        buffers: _RequestMcpToolBuffers,
        *,
        skip_office_claw: bool,
    ) -> dict[str, dict[str, Any]] | None:
        """企业版：丢弃与管理端 MCP 模板不一致的请求级连接器。

        模板快照取自 ``_startup_config_base.mcp.servers``（企业配置加载时整表
        替换）。不一致的连接器不建连、不注册，并记入 unavailable_connectors
        供目录工具提示；模板为空时全部拒绝（fail-closed）。个人版不进入本路径。
        """
        if not request_mcp_servers:
            return request_mcp_servers
        candidates = {
            name: config
            for name, config in request_mcp_servers.items()
            if not (skip_office_claw and name == "office-claw")
        }
        config_base = getattr(self, "_startup_config_base", None)
        kept, rejected = filter_request_mcp_servers_by_template(
            candidates,
            extract_enabled_mcp_server_entries(
                config_base if isinstance(config_base, dict) else {}
            ),
        )
        if rejected:
            resource_id = _enterprise_resource_id_from_request(request)
            for name, reason in rejected.items():
                logger.warning(
                    "[JiuWenSwarmDeepAdapter] enterprise request MCP connector rejected: "
                    "request_id=%s session_id=%s enterprise_resource_id=%s name=%s reason=%s",
                    request.request_id, request.session_id, resource_id, name, reason,
                )
                buffers.unavailable_connectors[name] = reason
        result = dict(kept or {})
        if skip_office_claw and "office-claw" in request_mcp_servers:
            result["office-claw"] = request_mcp_servers["office-claw"]
        return result or None

    async def _register_request_mcp_tools(
        self,
        request: AgentRequest,
        generation: OfficeClawMcpRegistration,
        server_names: list[str],
        office_claw_config: dict[str, Any] | None,
        request_mcp_servers: dict[str, dict[str, Any]] | None,
    ) -> OfficeClawMcpRegistration:
        """Discover all sources, then install and publish only the current generation."""
        if self._instance is None:
            return self._activate_empty_request_scoped_mcp_registration(generation)
        buffers = _RequestMcpToolBuffers()
        invocation_id = ""
        registration: OfficeClawMcpRegistration | None = None

        def _registration() -> OfficeClawMcpRegistration:
            return OfficeClawMcpRegistration(
                request_id=request.request_id,
                session_id=generation.session_id,
                tool_ids=tuple(buffers.tool_ids),
                tool_names=tuple(buffers.tool_names),
                tool_instances=tuple(buffers.registered_tools),
                invocation_id=invocation_id,
            )

        try:
            if is_enterprise():
                request_mcp_servers = self._filter_request_mcp_servers_by_enterprise_template(
                    request, request_mcp_servers, buffers,
                    skip_office_claw=office_claw_config is not None,
                )
            if server_names:
                invocation_id = await self._append_registry_mcp_server_tools(
                    request, server_names, buffers,
                )
            # Preserve source priority: registry -> leftovers -> office-claw when
            # a registry list is present; otherwise office-claw -> connectors.
            if office_claw_config is not None and not server_names:
                invocation_id = await self._append_identity_pinned_office_claw_tools(
                    request, office_claw_config, buffers,
                )
            if request_mcp_servers:
                invocation_id = await self._append_request_mcp_server_tools(
                    request, request_mcp_servers, buffers, invocation_id,
                    skip_office_claw=office_claw_config is not None,
                )
            if office_claw_config is not None and server_names:
                legacy_invocation_id = await self._append_identity_pinned_office_claw_tools(
                    request, office_claw_config, buffers, yield_to_existing=True,
                )
                # 注册面的系统条目已绑定调用身份时，旧字段的同名工具让位，身份也以注册面为准。
                invocation_id = invocation_id or legacy_invocation_id

            if buffers.unavailable_connectors:
                logger.warning(
                    "[JiuWenSwarmDeepAdapter] request-scoped MCP connectors unavailable this request: "
                    "request_id=%s connectors=%s", request.request_id, buffers.unavailable_connectors,
                )
                for tool, _strict in buffers.pending_tools:
                    if tool.server_name == "office-claw" or tool.catalog_host:
                        tool.set_unavailable_connectors(buffers.unavailable_connectors)

            if not replace_request_scoped_mcp_registration(generation, generation):
                logger.info("[latency] stage=2 name=mcp request_id=%s", request.request_id)
                mark_request_stage(request.request_id, "mcp")
                return generation
            # There must be no await from this guard through publication: a slow
            # old discovery must never overwrite a newer request's tool bindings.
            install_started = time.perf_counter()
            self._install_staged_request_mcp_tools(buffers)
            install_ms = (time.perf_counter() - install_started) * 1000
            registration = _registration()
            if not replace_request_scoped_mcp_registration(generation, registration):
                raise RuntimeError("request-scoped MCP generation superseded during install")
            self._active_office_claw_mcp = registration
            set_agent_office_claw_tool_ids(self._instance, registration.tool_ids)
            from jiuwenswarm.agents.harness.common.tools.deepresearch.mcp_search import fully_admitted_servers
            research_servers = fully_admitted_servers(
                buffers.research_servers, buffers.research_tool_names,
                [(tool.server_name, tool.card.name) for tool in registration.tool_instances],
            )
            self._deepresearch_mcp_snapshot = (registration, research_servers, frozenset(server_names))
            publish_live_office_claw_allowlist(registration.tool_ids)
            for tool in registration.tool_instances:
                register_live_office_claw_tool_instance(tool, registration.tool_ids)
            self._sync_office_claw_allowlist_to_progressive_rail(
                registration.tool_ids,
                delivery_thread_id=_office_claw_thread_id_from_tools(buffers.registered_tools),
                invocation_id=invocation_id,
            )
            logger.info(
                "[JiuWenSwarmDeepAdapter] request-scoped MCP registered: "
                "request_id=%s session_id=%s tools=%s registered=%s skipped=%s install_ms=%.1f",
                request.request_id, request.session_id, buffers.tool_names,
                len(buffers.tool_ids), len(buffers.pending_tools) - len(buffers.tool_ids), install_ms,
            )
            logger.info("[latency] stage=2 name=mcp request_id=%s", request.request_id)
            mark_request_stage(request.request_id, "mcp")
            return registration
        except (asyncio.CancelledError, McpRegistryChatError, UnknownMcpServerError, DisabledMcpServerError) as exc:
            if not isinstance(exc, asyncio.CancelledError):
                # fail-closed 前留痕：server.log 里此前没有对应错误记录，线上只能靠 session history 反推。
                logger.warning(
                    "[JiuWenSwarmDeepAdapter] chat MCP snapshot failed; aborting request (fail-closed): "
                    "request_id=%s session_id=%s servers=%s error=%s",
                    request.request_id, request.session_id, server_names, exc,
                )
            await self.cleanup_request_scoped_office_claw_mcp(registration or _registration())
            revoke_request_scoped_mcp_registration(generation)
            raise
        except Exception as exc:
            # Restore the empty generation before cleanup can yield. Use the
            # published object's identity so rollback cannot retain a dead
            # registration or overwrite a concurrent newer request.
            if registration is not None:
                replace_request_scoped_mcp_registration(registration, generation)
            await self.cleanup_request_scoped_office_claw_mcp(registration or _registration())
            logger.warning(
                "[JiuWenSwarmDeepAdapter] request-scoped MCP registration failed; "
                "continuing without tools: request_id=%s error=%s", request.request_id, exc,
            )
            return self._activate_empty_request_scoped_mcp_registration(generation)

    async def register_request_scoped_office_claw_mcp(
        self, request: AgentRequest,
    ) -> OfficeClawMcpRegistration:
        """Install Relay MCP tools and publish their lifetime to in-process Teams.

        mcp_server_list keeps priority over overlapping request_mcp_servers;
        unlisted connectors and identity-pinned office-claw tools are retained.
        Empty requests still own a generation so members cannot reuse old tools.
        """
        server_list = extract_mcp_server_list(request.params)
        raw_config = extract_office_claw_mcp(request.params)
        request_mcp_servers = extract_request_mcp_servers(request.params)
        generation = OfficeClawMcpRegistration(
            request_id=request.request_id, session_id=_session_adapter_key(request.session_id),
            tool_ids=(), tool_names=(),
        )
        publish_request_scoped_mcp_registration(generation)
        if server_list is not None:
            request_mcp_servers, dropped = _leftover_request_mcp_servers(
                request_mcp_servers, server_list,
            )
            if dropped:
                logger.info(
                    "[JiuWenSwarmDeepAdapter] registry covers request connectors: "
                    "request_id=%s names=%s", request.request_id, dropped,
                )
            if server_list:
                return await self._register_mcp_from_registry(
                    request, server_list, office_claw_config=raw_config,
                    leftover_servers=request_mcp_servers, generation=generation,
                )
        return await self._register_request_mcp_tools(
            request, generation, [], raw_config, request_mcp_servers,
        )

    def _owned_office_claw_tool_ids(self) -> frozenset[str]:
        active = self._active_office_claw_mcp
        if active is None:
            return frozenset()
        return frozenset(active.tool_ids)

    def _install_office_claw_ability_card(self, card: ToolCard) -> None:
        """Register a request-scoped OfficeClaw tool card by short name.

        Same-id rebinds are allowed. A different id is replaced only when the
        existing card belongs to this adapter's active registration; otherwise
        registration fails hard so a concurrent request cannot silently steal
        the short-name mapping.
        """

        if self._instance is None:
            raise RuntimeError("OfficeClaw MCP ability install requires an initialized agent")
        ability_manager = self._instance.ability_manager
        tool_name = str(card.name or "").strip()
        tool_id = str(card.id or "").strip()
        if not tool_name or not tool_id:
            raise RuntimeError("OfficeClaw MCP tool card is missing name or id")

        existing = None
        getter = getattr(ability_manager, "get", None)
        if callable(getter):
            existing = getter(tool_name)
        existing_id = str(getattr(existing, "id", "") or "") if existing is not None else ""

        if existing is not None and existing_id and existing_id != tool_id:
            if existing_id in self._owned_office_claw_tool_ids():
                try:
                    ability_manager.remove(tool_name)
                except Exception as exc:
                    raise RuntimeError(
                        f"failed to replace owned OfficeClaw MCP ability: {tool_name}"
                    ) from exc
                try:
                    Runner.resource_mgr.remove_tool(existing_id)
                except Exception as exc:
                    logger.warning(
                        "[JiuWenSwarmDeepAdapter] failed to remove replaced OfficeClaw MCP "
                        "resource: tool_id=%s error=%s",
                        existing_id,
                        exc,
                    )
            elif is_request_scoped_mcp_tool_id(existing_id):
                # Foreign request-scoped tool (different request scope) owns the
                # short name. Fail closed so a concurrent request cannot silently
                # steal the mapping.
                raise RuntimeError(
                    f"OfficeClaw MCP tool name conflicts with an existing tool: {tool_name} "
                    f"(existing_id={existing_id}, new_id={tool_id})"
                )
            else:
                # The existing mapping points at a *built-in* agent tool (id does
                # not carry the request-scoped prefix). A connector tool merely
                # shadows a built-in short name — benign and common (e.g. a
                # ``filesystem`` connector exposing ``read_file``). Downgrade by
                # skipping just this tool so the rest of the connector and other
                # connectors still register, instead of rolling back the whole
                # request-scoped registration.
                raise OfficeClawMcpBuiltinNameConflict(
                    f"OfficeClaw MCP connector tool '{tool_name}' shadows a built-in tool; "
                    f"skipping (existing_id={existing_id}, new_id={tool_id})",
                    existing_id=existing_id,
                )

        ability_result = ability_manager.add(card)
        added = getattr(ability_result, "added", None) if ability_result is not None else None
        if added is False:
            # Conflict-aware AbilityManager kept the existing card. Retry once if
            # we own it; otherwise fail closed.
            existing = getter(tool_name) if callable(getter) else None
            existing_id = str(getattr(existing, "id", "") or "") if existing is not None else ""
            if existing_id and existing_id in self._owned_office_claw_tool_ids():
                ability_manager.remove(tool_name)
                ability_result = ability_manager.add(card)
                added = getattr(ability_result, "added", None) if ability_result is not None else None
            if added is False:
                if existing_id and is_request_scoped_mcp_tool_id(existing_id):
                    raise RuntimeError(
                        f"OfficeClaw MCP tool name conflicts with an existing tool: {tool_name}"
                    )
                raise OfficeClawMcpBuiltinNameConflict(
                    f"OfficeClaw MCP connector tool '{tool_name}' shadows a built-in tool; "
                    f"skipping (existing_id={existing_id or '-'}, new_id={tool_id})",
                    existing_id=existing_id or "",
                )

        # Legacy AbilityManager.add() returns None and may overwrite by name.
        # Always verify the short-name mapping lands on *this* card id so a
        # conflict-aware or raced manager cannot leave a foreign bind in place.
        installed = getter(tool_name) if callable(getter) else None
        installed_id = str(getattr(installed, "id", "") or "") if installed is not None else ""
        if installed_id != tool_id:
            if installed_id and is_request_scoped_mcp_tool_id(installed_id):
                # Foreign request-scoped tool stole the short name: fail closed.
                raise RuntimeError(
                    f"OfficeClaw MCP tool name conflicts with an existing tool: {tool_name} "
                    f"(existing_id={installed_id or '-'}, new_id={tool_id})"
                )
            # Otherwise the mapping points at a built-in tool: downgrade by
            # skipping this connector tool rather than rolling back the whole
            # registration.
            raise OfficeClawMcpBuiltinNameConflict(
                f"OfficeClaw MCP connector tool '{tool_name}' shadows a built-in tool; "
                f"skipping (existing_id={installed_id or '-'}, new_id={tool_id})",
                existing_id=installed_id or "",
            )

    async def cleanup_request_scoped_office_claw_mcp(
        self,
        registration: OfficeClawMcpRegistration | None,
    ) -> None:
        """Best-effort removal of tools installed for one Relay request."""

        if registration is None:
            return
        revoke_request_scoped_mcp_registration(registration)
        for registered_tool in registration.tool_instances:
            unregister_live_office_claw_tool_instance(registered_tool)
        for tool_id in registration.tool_ids:
            try:
                Runner.resource_mgr.remove_tool(tool_id)
            except Exception as exc:
                logger.warning(
                    "[JiuWenSwarmDeepAdapter] request-scoped OfficeClaw MCP resource cleanup failed: "
                    "request_id=%s tool_id=%s error=%s",
                    registration.request_id,
                    tool_id,
                    exc,
                )
        if self._instance is not None:
            ability_manager = self._instance.ability_manager
            getter = getattr(ability_manager, "get", None)
            owned_ids = frozenset(registration.tool_ids)
            for tool_name in registration.tool_names:
                try:
                    existing = getter(tool_name) if callable(getter) else None
                    existing_id = (
                        str(getattr(existing, "id", "") or "") if existing is not None else ""
                    )
                    # Only drop the short-name mapping when it still points at
                    # this request's tool id — never delete another request's bind.
                    if existing is None:
                        continue
                    if existing_id and existing_id not in owned_ids:
                        logger.warning(
                            "[JiuWenSwarmDeepAdapter] skip OfficeClaw MCP ability cleanup; "
                            "short name rebound: request_id=%s tool=%s existing_id=%s",
                            registration.request_id,
                            tool_name,
                            existing_id,
                        )
                        continue
                    ability_manager.remove(tool_name)
                except Exception as exc:
                    logger.warning(
                        "[JiuWenSwarmDeepAdapter] request-scoped OfficeClaw MCP ability cleanup failed: "
                        "request_id=%s tool=%s error=%s",
                        registration.request_id,
                        tool_name,
                        exc,
                    )
        if (
            self._active_office_claw_mcp is not None
            and self._active_office_claw_mcp.request_id == registration.request_id
        ):
            self._active_office_claw_mcp = None
            self._deepresearch_mcp_snapshot = None
            self._sync_office_claw_allowlist_to_progressive_rail(None)
            # Only clear the shared AM allowlist when we are cleaning the *current*
            # active registration. A superseded request's cleanup must not wipe the
            # newer request's allowlist (ask_user resume race → active_id empty).
            clear_agent_office_claw_tool_ids(self._instance)
        elif self._active_office_claw_mcp is None:
            clear_agent_office_claw_tool_ids(self._instance)
            self._sync_office_claw_allowlist_to_progressive_rail(None)
        else:
            logger.info(
                "[JiuWenSwarmDeepAdapter] cleanup skipped clearing active OfficeClaw "
                "allowlist: cleaned_request=%s active_request=%s",
                registration.request_id,
                self._active_office_claw_mcp.request_id,
            )
        revoke_live_office_claw_allowlist(registration.tool_ids)
        # connection_scope: request 的连接归本请求独占，请求结束（含取消、报错、审批中断）即关。
        # 放在上面的状态清理之后：这里可能挂起，清理被取消时不能把活动注册留在半清状态。
        try:
            await retire_request_owned_mcp_workers(
                registration.tool_instances, request_id=registration.request_id,
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "[JiuWenSwarmDeepAdapter] request-owned MCP connection close failed: "
                "request_id=%s error=%s",
                registration.request_id,
                exc,
            )
        # 销毁本请求池化的长生命周期 stdio session（如 chrome-devtools-mcp 浏览器进程），
        # 以免其活过 chat.send。best-effort，不阻塞清理。
        try:
            await release_request_scoped_mcp_sessions(registration.request_id)
        except Exception as exc:
            logger.warning(
                "[JiuWenSwarmDeepAdapter] request-scoped MCP session release failed: "
                "request_id=%s error=%s",
                registration.request_id,
                exc,
            )
        logger.info(
            "[JiuWenSwarmDeepAdapter] request-scoped OfficeClaw MCP cleaned up: request_id=%s",
            registration.request_id,
        )

    def _sync_office_claw_allowlist_to_progressive_rail(
        self,
        tool_ids: tuple[str, ...] | list[str] | frozenset[str] | None,
        *,
        delivery_thread_id: str | None = None,
        invocation_id: str | None = None,
    ) -> None:
        """Keep ProgressiveToolRail's interaction-round allowlist in sync."""

        rail = getattr(self, "_progressive_tool_rail", None)
        setter = getattr(rail, "set_office_claw_active_tool_ids", None)
        if not callable(setter):
            return
        try:
            setter(
                tool_ids,
                delivery_thread_id=delivery_thread_id,
                invocation_id=invocation_id,
            )
        except TypeError:
            # Older rail signature without keyword binding metadata.
            setter(tool_ids)
        except Exception as exc:
            logger.warning(
                "[JiuWenSwarmDeepAdapter] failed to sync OfficeClaw allowlist to "
                "ProgressiveToolRail: %s",
                exc,
            )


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


    def _iter_runtime_audio_tools(self, agent_id: str | None) -> list[Any]:
        """Return metadata-only audio tools unless a complete audio model is configured."""
        cfg = self._audio_model_config or AudioModelConfig()
        tools = list(
            create_audio_tools(
                language=self._resolve_runtime_language(),
                audio_model_config=cfg,
                agent_id=agent_id,
            )
        )
        if self._audio_model_config is not None:
            return tools
        return [tool for tool in tools if tool.card.name == "audio_metadata"]


    def _resolve_default_model_mcc_for_log(self) -> tuple[dict[str, Any], dict[str, str]]:
        """与 ``_create_model`` 同源解析 default 槽位（``get_default_models`` + react 回退）。"""
        meta: dict[str, str] = {}
        config = self._startup_config_base if isinstance(self._startup_config_base, dict) else {}
        entries = get_default_models(config) if config else []
        section = entries[0] if entries and isinstance(entries[0], dict) else {}
        meta["template_name"] = str(section.get("template_name") or "").strip()
        meta["template_id"] = str(section.get("template_id") or "").strip()

        mcc = dict(section.get("model_client_config") or {})
        react = config.get("react") if isinstance(config.get("react"), dict) else {}
        react_mcc = react.get("model_client_config")
        react_mcc = react_mcc if isinstance(react_mcc, dict) else {}

        if not str(mcc.get("model_name") or "").strip():
            mcc["model_name"] = (
                react_mcc.get("model_name")
                or react.get("model_name")
                or read_env("MODEL_NAME", "")
                or "gpt-4"
            )
        if not str(mcc.get("client_provider") or "").strip():
            mcc["client_provider"] = (
                react_mcc.get("client_provider")
                or read_env("MODEL_PROVIDER", "")
            )
        if not str(mcc.get("api_base") or "").strip():
            mcc["api_base"] = react_mcc.get("api_base") or read_env("API_BASE", "")
        if not str(mcc.get("api_key") or "").strip():
            mcc["api_key"] = react_mcc.get("api_key") or read_env("API_KEY", "")
        return mcc, meta

    def _collect_default_model_log_fields(self) -> dict[str, str]:
        """收集 default 槽位字段，供启动日志单行输出（空值保留为占位）。"""
        fields: dict[str, str] = {"source": self._model_config_source}

        if self._model_client_config is not None:
            mcc_obj = self._model_client_config
            mcc = {
                "model_name": getattr(mcc_obj, "model_name", "") or "",
                "client_provider": getattr(mcc_obj, "client_provider", "")
                or getattr(mcc_obj, "provider", "")
                or "",
                "api_base": getattr(mcc_obj, "api_base", "") or "",
                "api_key": getattr(mcc_obj, "api_key", ""),
            }
            meta = {"template_name": "", "template_id": ""}
        else:
            mcc, meta = self._resolve_default_model_mcc_for_log()

        fields["template_name"] = meta.get("template_name", "")
        fields["template_id"] = meta.get("template_id", "")
        fields["model_id"] = str(mcc.get("model_name") or "").strip()
        fields["provider"] = str(
            mcc.get("client_provider") or mcc.get("provider") or ""
        ).strip()
        fields["api_base"] = str(mcc.get("api_base") or "").strip()
        fields["api_key"] = _mask_model_secret(mcc.get("api_key"))
        return fields

    def _format_active_model_startup_log(self) -> str:
        """仅输出 default 槽位模型配置（启动日志）。"""
        fields = self._collect_default_model_log_fields()
        order = (
            "source",
            "template_name",
            "template_id",
            "model_id",
            "provider",
            "api_base",
            "api_key",
        )

        def _fmt_value(key: str, value: str) -> str:
            if key == "api_key":
                return value or "(empty)"
            return value if value else "(empty)"

        return "; ".join(f"{key}={_fmt_value(key, fields[key])}" for key in order)

    def _log_active_model_on_startup(self, *, phase: str = "create_instance") -> None:
        logger.info(
            "[JiuWenSwarmDeepAdapter] Agent 已启动(%s)，当前使用模型: %s",
            phase,
            self._format_active_model_startup_log(),
        )

    def _merge_enterprise_models_into_config(
        self, config_base: dict[str, Any]
    ) -> dict[str, Any]:
        """Deprecated compatibility delegate for the former adapter API."""
        from jiuwenswarm.common.config_provider import (
            apply_enterprise_models_and_mcp,
        )

        merged, applied, mcp_applied = apply_enterprise_models_and_mcp(
            config_base, self._enterprise_config
        )
        if applied:
            self._model_config_source = "enterprise_policy"
            logger.info(
                "[JiuWenSwarmDeepAdapter] using enterprise model config: slots=%s",
                list(self._enterprise_config.models),
            )
        if mcp_applied:
            logger.info(
                "[JiuWenSwarmDeepAdapter] using enterprise MCP config: count=%s",
                len(getattr(self._enterprise_config, "mcp", None) or []),
            )
        return merged

    def _merge_enterprise_mcp_into_config(
        self, config_base: dict[str, Any]
    ) -> dict[str, Any]:
        """Deprecated compatibility delegate for the centralized MCP policy."""
        from jiuwenswarm.common.config_provider import apply_enterprise_mcp

        merged, applied = apply_enterprise_mcp(config_base, self._enterprise_config)
        if applied:
            logger.info(
                "[JiuWenSwarmDeepAdapter] using enterprise MCP config: count=%s",
                len(getattr(self._enterprise_config, "mcp", None) or []),
            )
        return merged

    async def _refresh_enterprise_config_for_reload(self) -> None:
        """Deprecated compatibility delegate for refreshing the config source."""
        from jiuwenswarm.common.config_provider import refresh_config_source

        cached = self._enterprise_config
        if cached is None:
            await refresh_config_source()
            return
        routing = getattr(cached, "routing", None)
        if routing is None:
            await refresh_config_source()
            return
        try:
            await refresh_config_source()
            request = AgentRequest(
                request_id="enterprise-config-refresh",
                channel_id="default",
                req_method=ReqMethod.AGENT_RELOAD_CONFIG,
                params=routing.as_dict(),
            )
            await self._load_enterprise_config(request)
        except Exception as exc:  # noqa: BLE001
            # _load_enterprise_config 失败时不得留下 None：后续 merge 会清掉全部 MCP。
            self._enterprise_config = cached
            logger.warning(
                "[JiuWenSwarmDeepAdapter] refresh enterprise config on reload failed: %s",
                exc,
            )

    async def _load_enterprise_config(
        self, request: AgentRequest | None, *, base: dict | None = None,
    ):
        """Deprecated adapter delegate for the unified agent config resolver."""
        from jiuwenswarm.common.config_provider import resolve_agent_config

        cached_policy = getattr(self, "_enterprise_config", None)
        cached_resource_id = getattr(self, "_enterprise_config_resource_id", None)
        result = await resolve_agent_config(
            base if base is not None else {}, request=request,
            service_id=getattr(self, "_service_id", None),
            agent_id=getattr(self, "_agent_id", None),
            workspace_key=getattr(self, "_workspace_key", None),
            cached_policy=cached_policy,
        )
        loaded = result.policy
        self._enterprise_config = loaded
        if loaded is None:
            self._enterprise_config_resource_id = None
        elif request is None and loaded is cached_policy:
            self._enterprise_config_resource_id = cached_resource_id
        else:
            self._enterprise_config_resource_id = (
                _enterprise_resource_id_from_request(request)
                if request is not None
                else str(getattr(loaded, "resource_id", "") or "").strip()
            ) or None
        self._model_config_source = "config.yaml"
        if loaded is not None and (
            getattr(loaded, "models", None) or getattr(loaded, "embedding", None)
        ):
            self._model_config_source = "enterprise_policy"
            logger.info(
                "[JiuWenSwarmDeepAdapter] using enterprise model config: slots=%s",
                list(getattr(loaded, "models", {}) or {}),
            )
        if loaded is not None and is_enterprise():
            logger.info(
                "[JiuWenSwarmDeepAdapter] using enterprise MCP config: count=%s",
                len(getattr(loaded, "mcp", None) or []),
            )
        self._agent_permissions_body = resolve_permissions_body_from_enterprise(loaded)
        self._permissions_persist_agent_id = None
        if loaded is not None and self._skill_manager is not None:
            try:
                await self._skill_manager.apply_skill_source_configs(
                    getattr(loaded, "extension_config", None)
                )
            except Exception as exc:  # noqa: BLE001
                # SourceManager applies revisions atomically; a bad revision leaves
                # the last valid registry active for existing requests.
                logger.error(
                    "[JiuWenSwarmDeepAdapter] skill source config rejected: %s",
                    exc,
                )
        if request is not None:
            self._remember_permission_routing(request=request)
        if loaded is None and request is not None and is_enterprise():
            identity = self._permission_routing
            logger.warning(
                "[JiuWenSwarmDeepAdapter] no effective enterprise config loaded "
                "(group_id=%s bot_id=%s user_id=%s)",
                identity.get("group_id"),
                identity.get("bot_id"),
                identity.get("user_id"),
            )
        return result

    async def prepare_skill_source_config(self, request: AgentRequest) -> None:
        """Load the effective policy before a source RPC, even before chat startup."""
        base = (
            self._config_base_cache
            if isinstance(self._config_base_cache, dict)
            else get_config()
        )
        await self._load_enterprise_config(request, base=base)

    def _inject_extension_config_into_inputs(self, inputs: dict[str, Any]) -> None:
        """将企业策略中的 extension_config 注入 inputs（替代 ee gateway channel_context 透传）。

        优先使用 inputs 里已有的列表（例如上游透传），否则从企业策略加载。
        过滤后**同时**写入 ``inputs["extension_config"]`` 与
        ``inputs["run"]["context"]["extra"]["extension_config"]``，保证 Rails
        从 ``run_context.extra`` 读取时与顶层一致。
        """
        if not is_enterprise():
            return
        from jiuwenswarm.agents.harness.common.rails.extension_config_util import (
            write_extension_config_into_inputs,
        )

        enterprise_raw = None
        if self._enterprise_config is not None:
            candidate = getattr(self._enterprise_config, "extension_config", None)
            if isinstance(candidate, list):
                enterprise_raw = candidate

        ext_config = write_extension_config_into_inputs(inputs, enterprise_raw)
        if ext_config:
            logger.info(
                "[JiuWenSwarmDeepAdapter] extension_config injected from enterprise config: count=%s",
                len(ext_config),
            )


    def _refresh_multimodal_configs(
        self,
        config_base: dict[str, Any],
    ) -> None:
        """Refresh cached multimodal configs and live tool instances."""
        for group in MULTIMODAL_ENV_GROUP_KEYS:
            if dedicated_multimodal_model_configured(config_base, group):
                continue
            if multimodal_env_anchor_present(group):
                continue
            clear_multimodal_env_groups([group])

        self._vision_model_config = _build_vision_model_config(config_base)
        self._audio_model_config = _build_audio_model_config(config_base)
        self._video_model_config = _build_video_model_config(config_base)
        self._image_gen_model_config = _build_image_gen_model_config(config_base)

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
                language=self._resolve_runtime_language(),
                vision_model_config=self._vision_model_config,
                agent_id=agent_id,
                operation=self._sys_operation,
            ),
            warn_label="vision tools",
        )

        desired_audio_tools = self._iter_runtime_audio_tools(agent_id)
        if self._audio_tools_registered:
            current_names = {tool.card.name for tool in self._audio_tools}
            desired_names = {tool.card.name for tool in desired_audio_tools}
            if current_names != desired_names:
                self._remove_registered_tools(self._audio_tools)
                self._audio_tools = []
                self._audio_tools_registered = False
        self._audio_tools, self._audio_tools_registered = self._sync_tool_group(
            current_tools=self._audio_tools,
            registered=self._audio_tools_registered,
            enabled=bool(desired_audio_tools),
            create_fn=lambda: desired_audio_tools,
            warn_label="audio tools",
        )

        _, self._video_tool_registered = self._sync_tool_group(
            current_tools=mark_stateless([video_understanding]),
            registered=self._video_tool_registered,
            enabled=bool(self._video_model_config),
            create_fn=lambda: mark_stateless([video_understanding]),
            warn_label="video tool",
        )

        _, self._image_gen_tool_registered = self._sync_tool_group(
            current_tools=mark_stateless([generate_image]),
            registered=self._image_gen_tool_registered,
            enabled=bool(self._image_gen_model_config),
            create_fn=lambda: mark_stateless([generate_image]),
            warn_label="generate_image tool",
        )

    def _tools_in_ability_manager(self, tools: list[Any]) -> bool:
        if not tools or self._instance is None:
            return False
        ability_manager = getattr(self._instance, "ability_manager", None)
        if ability_manager is None:
            return False
        for tool in tools:
            name = str(getattr(getattr(tool, "card", None), "name", "") or "")
            if not name or ability_manager.get(name) is None:
                return False
        return True

    def _sync_preinstance_runtime_tools_to_ability_manager(self) -> None:
        """Sync tools registered before DeepAgent existed into ability_manager.

        ``_get_tool_cards`` registers multimodal instances into the resource
        manager before ``create_deep_agent`` exists, so the fresh
        AbilityManager does not know about them until they are added here.
        """
        if self._instance is None:
            return
        ability_manager = getattr(self._instance, "ability_manager", None)
        if ability_manager is None:
            return
        for tools in (
            list(self._vision_tools or []),
            list(self._audio_tools or []),
        ):
            if not tools or self._tools_in_ability_manager(tools):
                continue
            for tool in tools:
                card = getattr(tool, "card", None)
                if card is None:
                    continue
                try:
                    ability_manager.add(card)
                except Exception as exc:
                    logger.warning(
                        "[JiuWenSwarmDeepAdapter] ability_manager add failed: tool=%s error=%s",
                        getattr(card, "name", ""),
                        exc,
                    )

    def _sync_paid_search_tool_for_runtime(self) -> None:
        """Legacy hook: unified ``web_search`` replaces separate paid-search sync."""
        self._paid_search_tool = None
        self._paid_search_registered = False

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

    def _tenant_disk_ids(self) -> tuple[str, str]:
        """Return ``(service_id, agent_id)`` for on-disk tenant paths.

        Prefer request-side ``env_*`` ids so enterprise rewrite of
        ``self._agent_id`` (e.g. ``office_default``) does not divert checkpoint
        / prompt paths away from ``agent_office``.
        """
        from jiuwenswarm.server.runtime.tenant_agent_pool import TenantAgentPool

        service_id = TenantAgentPool.normalize_tenant_id(
            self._env_service_id if self._env_service_id is not None else self._service_id
        )
        agent_id = TenantAgentPool.normalize_tenant_id(
            self._env_agent_id if self._env_agent_id is not None else self._agent_id
        )
        return service_id, agent_id

    async def set_checkpoint(self) -> None:
        """Create / reuse a per-agent checkpointer under ``workspace_{key}/.checkpoint``."""
        if self._checkpointer is not None:
            self._bind_checkpointer_to_rails()
            return
        async with self._checkpoint_init_lock:
            if self._checkpointer is not None:
                self._bind_checkpointer_to_rails()
                return
            try:
                checkpoint_type = get_configured_checkpoint_type()
                user_ws = getattr(self, "_user_workspace_dir", None)
                if user_ws is not None:
                    env_svc = getattr(self, "_env_service_id", None)
                    svc = getattr(self, "_service_id", None)
                    env_agent = getattr(self, "_env_agent_id", None)
                    agent = getattr(self, "_agent_id", None)
                    checkpoint_path, tenant_scope = tenant_checkpoint_location(
                        user_ws,
                        service_id=env_svc if env_svc is not None else svc,
                        agent_id=env_agent if env_agent is not None else agent,
                    )
                else:
                    checkpoint_path = Path(get_checkpoint_dir())
                    tenant_scope = None

                conf = build_checkpointer_conf(
                    checkpoint_type,
                    checkpoint_path,
                    tenant_scope=tenant_scope,
                )
                await attach_enterprise_db_client_if_needed(
                    checkpoint_type,
                    conf,
                    is_enterprise_fn=is_enterprise,
                    build_mysql_engine=_build_mysql_async_engine,
                    build_postgresql_engine=_build_postgresql_async_engine,
                )

                checkpointer = await create_or_reuse_checkpointer(
                    checkpoint_type,
                    conf,
                    base_dir=checkpoint_path,
                )
                self._checkpointer = checkpointer
                # Do not set process-wide default here: distinct directories keep
                # independent instances, while same-root jsonl entries reuse one
                # instance via create_or_reuse_checkpointer().
                self._bind_checkpointer_to_rails()
                logger.info(
                    "[JiuWenSwarmDeepAdapter] checkpointer ready: type=%s %s",
                    checkpoint_type,
                    format_checkpointer_log_target(checkpoint_type, conf),
                )
            except CheckpointMigrationError as exc:
                logger.error("[JiuWenSwarmDeepAdapter] tenant checkpoint migration blocked initialization: %s", exc)
                raise
            except ValueError as exc:
                logger.error(
                    "[JiuWenSwarmDeepAdapter] invalid checkpointer configuration: %s",
                    exc,
                )
                raise
            except Exception as exc:
                logger.error(
                    "[JiuWenSwarmDeepAdapter] fail to setup checkpoint due to: %s",
                    exc,
                )
                # Fall back to process-default checkpointer so create_instance can proceed.
                # Use the return value (not a from-imported global): the singleton is
                # assigned inside checkpoint_db after import time.
                shared = await ensure_persistent_checkpointer()
                if self._checkpointer is None:
                    self._checkpointer = shared
                self._bind_checkpointer_to_rails()


    def _previous_model_reload_fingerprint(self) -> str | None:
        if self._last_reload_model_fingerprint is not None:
            return self._last_reload_model_fingerprint
        previous_config = getattr(self._instance, "_deep_config", None)
        return _model_reload_fingerprint(previous_config)

    def _previous_system_prompt_reload_fingerprint(self) -> str | None:
        if self._last_reload_system_prompt_fingerprint is not None:
            return self._last_reload_system_prompt_fingerprint
        previous_config = getattr(self._instance, "_deep_config", None)
        return _system_prompt_reload_fingerprint(previous_config)

    def _omit_unchanged_reload_fields(
        self,
        deep_cfg: DeepAgentConfig,
    ) -> tuple[dict[str, Any], dict[str, str]]:
        omitted_fields: dict[str, Any] = {}
        reload_fingerprints: dict[str, str] = {}

        model = getattr(deep_cfg, "model", None)
        model_fingerprint = _model_reload_fingerprint(deep_cfg)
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
        prompt_fingerprint = _system_prompt_reload_fingerprint(deep_cfg)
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


    def _commit_reload_fingerprints(self, reload_fingerprints: dict[str, str]) -> None:
        model_fingerprint = reload_fingerprints.get("model")
        if model_fingerprint is not None:
            self._last_reload_model_fingerprint = model_fingerprint
        prompt_fingerprint = reload_fingerprints.get("system_prompt")
        if prompt_fingerprint is not None:
            self._last_reload_system_prompt_fingerprint = prompt_fingerprint


    def _register_model_cache_entry(
        self,
        entry: dict[str, Any],
        name_counter: dict[str, int],
    ) -> None:
        """Register one model entry into the request-selectable model cache.

        统一注册入口。同一 identity 下凭证等价（api_key/custom_headers 同）即同一 owner，
        复用已有 cache key；凭证不同保留多条，继续判 ambiguous。
        """
        mcc = entry.get("model_client_config") or {}
        if not mcc.get("model_name"):
            return
        model_name = mcc["model_name"]
        try:
            model = _build_model_from_entry(
                mcc,
                entry.get("model_config_obj") or {},
                entry.get("modalities"),
            )
        except Exception as exc:
            logger.warning(
                "[JiuWenSwarmDeepAdapter] 跳过无效模型条目 %s: %s",
                model_name, exc,
            )
            return
        # 指纹取自已构建的 ModelClientConfig：回填 api_base/api_key、合并 tip headers 后才是实际凭证。
        model_ref = build_model_identity_reference(model_name, mcc)
        fp = build_model_credential_fingerprint(model.model_client_config)
        owners = self._model_identity_owners.setdefault(model_ref, {})
        cache_key = owners.get(fp)
        if cache_key is None:
            idx = name_counter.get(model_name, 0)
            name_counter[model_name] = idx + 1
            cache_key = f"{model_name}#{idx}"
            owners[fp] = cache_key
            self._model_cache[cache_key] = model
            self._model_name_to_keys.setdefault(model_name, []).append(cache_key)
            self._model_identity_to_keys.setdefault(model_ref, []).append(cache_key)
            self._model_entry_by_ref.setdefault(model_ref, copy.deepcopy(entry))
        else:
            logger.info("[JiuWenSwarmDeepAdapter] 复用等价模型登记 %s (%s)", model_name, cache_key)

        # 同时用纯 model_name 作为 key 指向 is_default=true 的条目
        if entry.get("is_default") is True:
            self._model_cache[model_name] = self._model_cache[cache_key]

        alias = entry.get("alias") or ""
        if alias and alias != model_name and alias not in self._model_cache:
            self._model_cache[alias] = self._model_cache[cache_key]

        tier_raw = entry.get("tier")
        if not tier_raw:
            return
        tier = str(tier_raw).strip().lower()
        if tier not in ("lite", "pro") or tier in self._tier_model_cache:
            return
        self._tier_model_cache[tier] = self._model_cache[cache_key]

    def _build_model_cache_from_defaults(self, config: dict) -> None:
        """从 models.defaults 列表构建模型缓存。

        key 使用 {model_name}#{index} 格式以支持同名模型共存。
        同时记录 _model_name_to_keys 映射以便按 model_name 查找。
        """
        self._model_name_to_keys.clear()
        self._model_identity_to_keys.clear()
        self._model_identity_owners.clear()
        self._tier_model_cache.clear()
        name_counter: dict[str, int] = {}

        for entry in get_default_models(config):
            self._register_model_cache_entry(entry, name_counter)

        # sidecar 模式：把 relay 落盘的 models.json 条目也登记进缓存，使具体模型的
        # model_ref（maas 端点哈希）能被 _resolve_model_by_identity 解析——这些哈希只在
        # models.json 里有，config.yaml 里没有（config.yaml 仅 glm-5.2 火山）。
        self._register_models_json_cache_entries(name_counter)

    def _register_models_json_cache_entries(self, name_counter: dict[str, int]) -> None:
        """把 sidecar 模式 relay 落盘的 models.json::defaults 条目登记进模型缓存。

        不按 model_name 跳过：同名不同 endpoint/provider 是不同 owner，跳过会丢掉 models.json
        独有的 model_ref。重复由 _register_model_cache_entry 按 identity + 凭证指纹判定。
        """
        try:
            from jiuwenswarm.agents.harness.common.rails.model_routing.capability import (
                _load_models_json,
            )
            models_json = _load_models_json()
        except Exception as exc:
            logger.debug(
                "[JiuWenSwarmDeepAdapter] models.json cache register skipped: %s", exc
            )
            return
        defaults = models_json.get("defaults") if isinstance(models_json, dict) else None
        if not isinstance(defaults, list):
            return
        for entry in defaults:
            if not isinstance(entry, dict):
                continue
            mcc = entry.get("model_client_config") or {}
            if not str(mcc.get("model_name") or "").strip():
                continue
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
            model = _build_model_from_entry(
                mcc,
                mco,
                modalities=default_model_config.get("modalities")
                if default_model_config.get("modalities") is not None
                else react_config.get("modalities"),
            )
            self._model_cache[model_name] = model
            model_ref = build_model_identity_reference(model_name, mcc)
            self._model_identity_to_keys.setdefault(model_ref, []).append(model_name)
            fp = build_model_credential_fingerprint(model.model_client_config)
            self._model_identity_owners.setdefault(model_ref, {})[fp] = model_name
        except Exception as exc:
            logger.warning(
                "[JiuWenSwarmDeepAdapter] 跳过无效模型条目(legacy) %s: %s",
                model_name, exc,
            )


    def _create_model(self, config: dict) -> Model:
        # 指纹比对：模型配置未变且缓存非空时跳过重建，避免热更新时反复销毁/重建 Model 实例
        new_fp = _models_config_fingerprint(config)
        if (
            new_fp == self._last_models_config_fingerprint
            and self._model_cache
            and self._model is not None
        ):
            logger.debug(
                "[JiuWenSwarmDeepAdapter] skip model cache rebuild: config unchanged"
            )
            return self._model

        previous_entries: dict[str, dict[str, Any]] = {}
        for ref in self._applied_model_refs:
            entry = self._model_entry_by_ref.get(ref)
            if entry is not None and len(self._model_identity_to_keys.get(ref, [])) == 1:
                previous_entries[ref] = entry
        self._model_cache.clear()
        self._model_name_to_keys.clear()
        self._model_identity_to_keys.clear()
        self._model_identity_owners.clear()
        self._model_entry_by_ref.clear()
        self._tier_model_cache.clear()
        _inject_attribution_to_config(config)
        self._build_model_cache_from_defaults(config)
        if not self._model_cache:
            self._build_model_cache_legacy(config)

        if not self._model_cache:
            # config.yaml 占位条目无效时,回退到进程环境变量(API_BASE/API_KEY/MODEL_NAME)
            env_fallback_counter: dict[str, int] = {}
            for entry in get_default_models({"models": {}}):
                try:
                    self._register_model_cache_entry(entry, env_fallback_counter)
                except Exception as exc:
                    logger.warning(
                        "[JiuWenSwarmDeepAdapter] 跳过无效环境变量模型条目: %s",
                        exc,
                    )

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
        self._retain_dropped_models(previous_entries)
        return self._model

    def _retain_dropped_models(self, previous_entries: dict[str, dict[str, Any]]) -> None:
        retained: list[str] = []
        for model_ref, entry in previous_entries.items():
            if model_ref in self._model_identity_to_keys:
                continue
            mcc = entry.get("model_client_config") or {}
            model_name = str(mcc.get("model_name") or "")
            try:
                model = _build_model_from_entry(mcc, entry.get("model_config_obj") or {}, entry.get("modalities"))
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "[JiuWenSwarmDeepAdapter] 保留重载前模型失败 %s: %s", model_name, exc
                )
                continue
            idx = 0
            while f"{model_name}#{idx}" in self._model_cache:
                idx += 1
            cache_key = f"{model_name}#{idx}"
            self._model_cache[cache_key] = model
            self._model_identity_to_keys[model_ref] = [cache_key]
            self._model_identity_owners[model_ref] = {
                build_model_credential_fingerprint(model.model_client_config): cache_key
            }
            self._model_entry_by_ref[model_ref] = entry
            if model_name not in self._model_name_to_keys and model_name not in self._model_cache:
                self._model_name_to_keys[model_name] = [cache_key]
            retained.append(cache_key)
        if retained:
            logger.info(
                "[JiuWenSwarmDeepAdapter] 保留重载前模型 %s", retained
            )


    def _resolve_model_by_identity(self, model_ref: str) -> Model:
        normalized_ref = normalize_model_identity_reference(model_ref)
        keys = self._model_identity_to_keys.get(normalized_ref, [])
        if not keys:
            raise ValueError(f"model reference owner not found: {normalized_ref!r}")
        if len(keys) != 1:
            raise ValueError(f"model reference owner is ambiguous: {normalized_ref!r}")
        model = self._model_cache.get(keys[0])
        if model is None:
            raise ValueError(f"model reference owner not found: {normalized_ref!r}")
        return model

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
            if len(keys) != 1:
                raise ValueError(
                    f"model name is ambiguous; provide model_ref: {requested!r}"
                )
            resolved = self._model_cache.get(keys[0])
            if resolved is not None:
                return resolved
        logger.warning(
            "[JiuWenSwarmDeepAdapter] 请求模型 %r 未登记，回退默认模型 %s",
            requested,
            getattr(getattr(self._model, "model_config", None), "model_name", ""),
        )
        return self._model

    def _lookup_model_by_name(self, requested_model_name: str = "") -> Model | None:
        """Look up a model by exact name/alias without falling back to default.

        Empty name returns None (caller decides fallback). Unknown name returns None.
        """
        requested = (requested_model_name or "").strip()
        if not requested:
            return None
        if requested in self._model_cache:
            return self._model_cache[requested]
        keys = self._model_name_to_keys.get(requested)
        if keys:
            if len(keys) != 1:
                raise ValueError(
                    f"model name is ambiguous; provide model_ref: {requested!r}"
                )
            return self._model_cache.get(keys[0])
        return None

    def _resolve_model(
        self,
        *,
        model_name: str = "",
        model_tier: str = "",
    ) -> tuple[Model, str | None]:
        """Resolve Model by model_name or model_tier; fall back to adapter default.

        Priority: valid model_name hit > valid model_tier (lite/pro) > self._model.
        Never hard-fails; second tuple element is reserved (always None today).
        """
        if self._model is None:
            raise RuntimeError("No model configured on adapter")

        name = (model_name or "").strip()
        if name:
            hit = self._lookup_model_by_name(name)
            if hit is not None:
                return hit, None
            logger.info(
                "[JiuWenSwarmDeepAdapter] 模型名无效 model_name=%r，尝试选用等级模型",
                model_name,
            )

        tier = (model_tier or "").strip().lower()
        if tier:
            if tier not in ("lite", "pro"):
                logger.info(
                    "[JiuWenSwarmDeepAdapter] 模型等级无效 model_tier=%r，回退主 Agent 默认模型",
                    model_tier,
                )
                return self._model, None
            model = self._tier_model_cache.get(tier)
            if model is None:
                logger.info(
                    "[JiuWenSwarmDeepAdapter] 模型等级未配置 model_tier=%r，回退主 Agent 默认模型",
                    tier,
                )
                return self._model, None
            return model, None

        if name:
            logger.info(
                "[JiuWenSwarmDeepAdapter] 模型名无效且无可用 model_tier=%r，回退主 Agent 默认模型",
                model_tier or None,
            )
        return self._model, None

    def _resolve_model_for_subagent(
        self,
        *,
        model_name: str = "",
        model_tier: str = "",
    ) -> tuple[Model, str | None]:
        """TaskTool / sessions_spawn model selection entrypoint."""
        return self._resolve_model(model_name=model_name, model_tier=model_tier)

    def _bind_subagent_model_resolver(self) -> None:
        """Expose adapter resolve on the DeepAgent instance for TaskTool."""
        if self._instance is None:
            return
        self._instance.resolve_subagent_model = self._resolve_model_for_subagent

    def _bind_subagent_runtime_config(self, config_base: dict[str, Any] | None = None) -> None:
        """Pass this instance's nesting limits into the root SubagentControl.

        A bad limit or an older SDK must not abort ``create_instance``. The
        instance then keeps the core defaults.
        """
        if self._instance is None:
            return
        try:
            import dataclasses

            from openjiuwen.harness.subagent_runtime.config import SubagentRuntimeConfig

            limits = subagent_runtime_limits(config_base)
            accepted = {item.name for item in dataclasses.fields(SubagentRuntimeConfig)}
            discarded = sorted(set(limits) - accepted)
            if discarded:
                logger.warning(
                    "[JiuWenSwarmDeepAdapter] subagent runtime config keys "
                    "not supported by SDK: %s",
                    discarded,
                )
            self._instance.subagent_runtime_config = SubagentRuntimeConfig(
                **{key: value for key, value in limits.items() if key in accepted}
            )
        except Exception as exc:
            logger.warning(
                "[JiuWenSwarmDeepAdapter] subagent runtime config binding failed: %s",
                exc,
                exc_info=True,
            )

    def _bind_subagent_authorization_wiring(self) -> None:
        """安装子 Agent Skill 动态授权装配（包装 create_subagent，不改 agent-core）。

        仅当父 Context 为 main scope 且动态授权开关开启时，子 Agent 创建才会
        追加 SubagentSkillAuthorizationRail + SubagentPermissionRail 委托 rail 对；
        其余情况零侵入。装配失败不得击穿 Agent 创建。
        """
        if self._instance is None:
            return
        try:
            from jiuwenswarm.agents.harness.common.tools.subagent_executor.authorization import (
                install_subagent_authorization_wiring,
            )

            install_subagent_authorization_wiring(
                self._instance,
                config_provider=self._resolve_skill_authorization_base_config,
            )
        except Exception:
            logger.warning(
                "[JiuWenSwarmDeepAdapter] subagent authorization wiring failed",
                exc_info=True,
            )

    def _subagent_ttse_consult_dependencies(self) -> Any | None:
        """子 Agent 查询父 TTSE 内部状态的唯一入口；始终读取当前实例。"""
        from jiuwenswarm.agents.harness.common.rails.subagent_ttse_consult_rail import (
            TTSEConsultDependencies,
        )

        if self._is_code_agent:
            return None
        rail = self._ttse_rail
        config = self._resolved_ttse_config()
        if rail is None or not get_ttse_enabled({"ttse": config}):
            return None
        if not coerce_config_bool(config.get("inject_enabled"), True):
            return None
        disabled = resolve_string_or_list_config(self._config_cache.get("disabled_tools"))
        live_disabled = getattr(self._disabled_tools_rail, "_disabled_tools", ())
        if "ttse_consult" in disabled or "ttse_consult" in live_disabled:
            return None
        store = getattr(rail, "_ttse_store", None)
        rail_config = getattr(rail, "_ttse_config", None)
        if store is None or rail_config is None or not rail_config.inject_enabled:
            return None
        return TTSEConsultDependencies(
            store=store,
            max_chars=int(getattr(rail_config, "consult_max_chars", 8000) or 8000),
            max_rules=int(getattr(rail_config, "consult_max_rules", 40) or 40),
            default_top_k=int(getattr(rail_config, "consult_top_k", 8) or 8),
            rrf_k=int(getattr(rail_config, "consult_rrf_k", 60) or 60),
        )

    def _bind_subagent_ttse_wiring(self) -> None:
        """为非 Code 实例装配查询入口，能力由父级 TTSE 状态和开关决定。"""
        if self._instance is None or self._is_code_agent:
            return
        try:
            from jiuwenswarm.agents.harness.common.tools.subagent_executor.ttse import (
                install_subagent_ttse_wiring,
            )

            install_subagent_ttse_wiring(
                self._instance, self._subagent_ttse_consult_dependencies,
            )
        except Exception:
            logger.warning("[subagent.ttse] wiring installation failed", exc_info=True)

    def _resolve_model_for_request(self, request: AgentRequest) -> Model:
        """根据请求中的 model_name 参数查找对应模型（支持别名），未匹配则回退默认模型。

        支持两种格式：
        - 纯 model_name：查找 is_default=true 的条目
        - {model_name}#{index}：查找指定索引的条目
        """
        requested = (request.params.get("model_name") or "").strip()
        model_ref = str(request.params.get("model_ref") or "").strip()
        if model_ref:
            model = self._resolve_model_by_identity(model_ref)
            actual = str(getattr(model.model_config, "model_name", "") or "").strip()
            if requested and requested != actual:
                raise ValueError(
                    f"model_name does not match model_ref: expected {requested!r}, found {actual!r}"
                )
        else:
            model = self._resolve_model_by_name(requested)
        if model is None:
            raise RuntimeError("No model configured for request")
        return model


    @staticmethod
    def _resolve_enable_read_image_multimodal(
        config: dict[str, Any], model: Any | None = None
    ) -> bool:
        """薄封装：唯一真源在 ``deep.model_factory``，保留类方法供子类/测试调用。"""
        return _resolve_enable_read_image_multimodal(config, model)

    def _native_image_input_enabled(self, config: dict[str, Any], model: Any | None) -> bool:
        # 看图能力只由逐模型 modalities 是否含 image 决定（未声明即不支持）。
        return _resolve_enable_read_image_multimodal(config, model)

    @staticmethod
    def _validate_checkpointer_consistency(
        freeze_checkpointer: Any,
        recover_checkpointer: Any,
    ) -> None:
        """冻结侧（实例级）与恢复侧（session/进程默认）checkpointer 不一致时告警。

        纯检查 + 日志，不改变任何赋值/绑定/创建逻辑。实例相同或底层 ``_kv_store``
        相同视为一致，不告警。
        """
        if freeze_checkpointer is None or recover_checkpointer is None:
            return
        if freeze_checkpointer is recover_checkpointer:
            return
        freeze_kv = getattr(freeze_checkpointer, "_kv_store", None)
        recover_kv = getattr(recover_checkpointer, "_kv_store", None)
        if freeze_kv is None or recover_kv is None:
            return
        if freeze_kv is recover_kv:
            return
        logger.warning(
            "[JiuWenSwarmDeepAdapter] checkpointer consistency mismatch on "
            "freeze/recover: freeze_kv=%r recover_kv=%r",
            freeze_kv,
            recover_kv,
        )


    def _catalog_context_window_tokens_for_request(
        self, request: AgentRequest
    ) -> int | None:
        """Read sibling ``context_window_tokens`` via request identity (not Model ``is``)."""
        from jiuwenswarm.server.runtime.agent_adapter.deep.context_window import (
            resolve_catalog_window_tokens,
        )

        params = request.params if isinstance(getattr(request, "params", None), dict) else {}
        entry_by_ref = getattr(self, "_model_entry_by_ref", None)
        identity_to_keys = getattr(self, "_model_identity_to_keys", None)
        if not isinstance(entry_by_ref, dict):
            entry_by_ref = {}
        if not isinstance(identity_to_keys, dict):
            identity_to_keys = {}
        return resolve_catalog_window_tokens(
            params=params,
            entry_by_ref=entry_by_ref,
            identity_to_keys=identity_to_keys,
            normalize_ref=normalize_model_identity_reference,
        )

    def _apply_request_context_window(
        self,
        request: AgentRequest,
        session_id: str | None,
        *,
        model_name: str = "",
    ) -> None:
        """Compose effective window and write this session's compression denominator.

        Deep main chat only. Call after model apply and pending reload, before invoke.
        Catalog max is resolved from request identity (model_ref / model_name), not
        Model object identity, so reload order need not change for this feature.

        Failures here must not abort the chat turn: window is a compression budget
        override, not a hard dependency of invoke.
        """
        from jiuwenswarm.server.runtime.agent_adapter.deep.context_window import (
            run_request_context_window_apply,
        )

        try:
            sid = str(session_id or "").strip()
            if not sid:
                return
            params = (
                request.params if isinstance(getattr(request, "params", None), dict) else {}
            )
            catalog_max = self._catalog_context_window_tokens_for_request(request)

            react_agent = None
            if self._instance is not None:
                react_agent = getattr(self._instance, "react_agent", None) or getattr(
                    self._instance, "_react_agent", None
                )
            context_engine = (
                getattr(react_agent, "context_engine", None) if react_agent else None
            )
            context = None
            if context_engine is not None:
                try:
                    context = context_engine.get_context(session_id=sid)
                except Exception:
                    logger.debug(
                        "[ModelWindow] get_context failed session=%s", sid, exc_info=True
                    )
                    context = None

            snapshots = getattr(self, "_context_window_override_snapshots", None)
            if not isinstance(snapshots, dict):
                self._context_window_override_snapshots = {}
                snapshots = self._context_window_override_snapshots

            log_model = str(model_name or params.get("model_name") or "").strip()
            run_request_context_window_apply(
                session_id=sid,
                params=params,
                catalog_max=catalog_max,
                context=context,
                context_engine=context_engine,
                snapshots=snapshots,
                model_name=log_model,
                log=logger,
            )
        except Exception:
            logger.warning(
                "[ModelWindow] apply failed; continuing without window override "
                "session=%s model=%s",
                session_id,
                model_name,
                exc_info=True,
            )

    def _apply_model_to_react_agent(self, model: Model) -> None:
        """将指定模型应用到 react_agent 实例（替换 _llm 和 _config 字段）。

        react_agent._railed_model_call 使用 self._config.model_name 作为 model= 参数，
        因此需要同时替换 _llm 和 _config 中的模型相关字段。
        """
        react_agent = getattr(self._instance, "_react_agent", None)
        if react_agent is None:
            return
        previous_model = getattr(react_agent, "_llm", None)
        if callable(getattr(react_agent, "set_llm", None)):
            react_agent.set_llm(model)
        config = getattr(react_agent, "_config", None)
        if config is not None:
            config.model_name = model.model_config.model_name
            config.model_client_config = model.model_client_config
            config.model_config_obj = model.model_config
        # 与 ModelRoutingRail 同口径：主模型切换后同步压缩器，避免压缩仍用无效模型名。
        try:
            from jiuwenswarm.agents.harness.common.rails.model_routing.compressor_sync import (
                sync_agent_compressor_models,
            )

            synced = sync_agent_compressor_models(
                react_agent,
                model,
                host=self._instance,
                previous_model=previous_model,
            )
            if synced:
                logger.info(
                    "[JiuWenSwarmDeepAdapter] compressor models synced after set_llm: count=%s model=%s",
                    synced,
                    getattr(model.model_config, "model_name", ""),
                )
        except Exception:
            logger.debug(
                "[JiuWenSwarmDeepAdapter] compressor model sync skipped",
                exc_info=True,
            )
        self._model_request_config = model.model_config
        # Keep adapter default + DeepAgent parent model in sync so omitted
        # task_tool model_* selectors inherit the currently switched model.
        self._model = model
        self._applied_model_refs.update(
            ref
            for ref, keys in self._model_identity_to_keys.items()
            if any(self._model_cache.get(key) is model for key in keys)
        )
        deep_config = getattr(self._instance, "_deep_config", None) or getattr(
            self._instance, "deep_config", None
        )
        if deep_config is not None:
            try:
                deep_config.model = model
            except Exception:
                logger.debug(
                    "[JiuWenSwarmDeepAdapter] failed to sync deep_config.model",
                    exc_info=True,
                )
            # 主模型切换后必须同步看图能力位：否则文本模型会继承上一个视觉模型的
            # enable_read_image_multimodal=True，导致 rail 误注入 + 摘掉 VQA。
            # 与自动路由（ModelRoutingRail.before_invoke 直接 set_llm）共用同一 helper
            # 收敛，避免换模入口漏同步。
            try:
                from jiuwenswarm.agents.harness.common.rails.model_routing.image_capability_sync import (
                    sync_agent_image_capability,
                )

                sync_agent_image_capability(self._instance, model)
            except Exception:
                logger.debug(
                    "[JiuWenSwarmDeepAdapter] failed to sync deep_config.enable_read_image_multimodal",
                    exc_info=True,
                )

    def restore_skill_turbo_model_from_resume_ctx(
        self, resume_ctx: dict[str, Any]
    ) -> None:
        resume_inputs = resume_ctx.get("inputs")
        resume_metadata = (
            resume_inputs.get("metadata") if isinstance(resume_inputs, dict) else None
        )
        model_identity = (
            resume_metadata.get(_SKILL_TURBO_MODEL_IDENTITY_KEY)
            if isinstance(resume_metadata, dict)
            else None
        )
        if not isinstance(model_identity, dict):
            raise RuntimeError(
                "SkillTurbo resume context missing model identity; please restart the task"
            )
        model_ref = str(model_identity.get("model_ref") or "").strip()
        saved_model_name = str(model_identity.get("model_name") or "").strip()
        if not model_ref:
            raise RuntimeError(
                "SkillTurbo resume context missing model_ref; please restart the task"
            )
        resolved_model = self._resolve_model_by_identity(model_ref)
        actual_model_name = str(
            getattr(resolved_model.model_config, "model_name", "") or ""
        ).strip()
        if saved_model_name and saved_model_name != actual_model_name:
            raise ValueError(
                "SkillTurbo resume model identity mismatch: "
                f"expected {saved_model_name!r}, found {actual_model_name!r}"
            )
        self._apply_model_to_react_agent(resolved_model)
        logger.info(
            "[JiuWenSwarmDeepAdapter] SkillTurbo resume model restored: "
            "model_name=%s model_ref=%s",
            actual_model_name,
            model_ref,
        )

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
        from jiuwenswarm.server.runtime.skill.skill_manager import (
            enabled_skills_from_environ,
        )

        skills_dirs = [Path(p) for p in self._resolve_skill_dirs()]
        disabled_skills = set(
            self._skill_manager.list_execution_disabled_skills()
            if self._skill_manager is not None
            else []
        )
        enabled = self._enabled_skills
        if is_skill_prebuilt_tenant(self._agent_id, self._service_id) and enabled is None:
            enabled = []
        elif enabled is None:
            raw = enabled_skills_from_environ()
            if raw is not None:
                enabled = [
                    item.strip()
                    for item in str(raw).replace(";", ",").split(",")
                    if item.strip()
                ]
        enabled_set = set(enabled) if enabled is not None else None
        visible: set[str] = set()
        for skills_dir in skills_dirs:
            try:
                for child in sorted(skills_dir.iterdir(), key=lambda path: path.name.lower()):
                    if not child.is_dir() or child.name.startswith("_") or child.name.startswith("."):
                        continue
                    if child.name in disabled_skills:
                        continue
                    if enabled_set is not None and child.name not in enabled_set:
                        continue
                    if (child / "SKILL.md").is_file():
                        visible.add(child.name)
            except OSError as exc:
                logger.warning("[JiuWenSwarmDeepAdapter] failed to scan visible skills: %s", exc)
        return visible


    def _create_sandbox_sys_operation(
        self,
        sandbox_url: str,
        sandbox_type: str,
        *,
        runtime: dict[str, Any] | None = None,
        project_dir: str | None = None,
        launcher_type: str | None = None,
        launcher_params: dict[str, Any] | None = None,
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
        shared_dir: str | None = None
        if is_enterprise() and self._workspace_dir:
            # 企业多租户：挂载当前 workspace 根，修复下载路径权限
            shared_dir = str(Path(self._workspace_dir).resolve().parent.parent)
        card = create_sandbox_sysop_card(
            sandbox_url,
            sandbox_type,
            files_runtime=runtime.get("files"),
            excluded_commands=runtime.get("excluded_commands"),
            idle_ttl_seconds=runtime.get("idle_ttl_seconds"),
            idle_check_interval=runtime.get("idle_check_interval"),
            fallback_on_failure=bool(runtime.get("fallback_on_failure", False)),
            project_dir=project_dir,
            is_code_agent=self._is_code_agent,
            startup_mode=get_jiuwenbox_startup_mode(),
            shared_dir=shared_dir,
            launcher_type=launcher_type,
            launcher_params=launcher_params,
        )
        return card

    def _resolve_project_dir_for_sandbox(self) -> str | None:
        """Resolve the active task/project root without mounting the server cwd."""
        task_root = getattr(self, "_sandbox_active_workspace_root", None)
        if task_root:
            return str(task_root)
        direct = getattr(self, "_project_dir", None)
        if direct:
            return str(direct)
        overrides = getattr(self, "_instance_overrides", None)
        if isinstance(overrides, dict):
            value = overrides.get("project_dir")
            if value:
                return str(value)
        return str(get_agent_root_dir())

    def _remote_workspace(self) -> str | None:
        """当前沙箱后端在载体内的工作区；数据留在宿主上的后端返回 None。

        来自后端的声明（launcher 类上的 ``remote_workspace`` 等类属性，由
        ``jiuwenswarm.server.sandbox_lifecycle.resolve_sandbox_backend`` 解析，经
        ``resolve_plugin_backend`` 这一个入口读取），只解析一次并缓存：后端声明和它的
        配置都不随请求变化。``sandbox.enabled`` 是运行时开关，不进这份缓存，由各调用方
        按需判定。配置读取失败时不缓存（下次重试）；配置不符合后端的配置模型时按后端
        默认值解析，与组卡保持一致。

        不依赖 ``self._sys_operation_card.mode``：agent 主 sysop 是 LOCAL，只有
        sandbox-bound rail 走沙箱，但 agent cwd / prompt 身份仍需按沙箱内部路径。
        """
        # 测试会绕过 __init__ 直接创建对象，所以缓存标记用带默认值的读取方式。
        if getattr(self, "_remote_workspace_resolved", False):
            return self._remote_workspace_value
        try:
            endpoint = get_sandbox_endpoint()
            launcher_type = str(endpoint.get("launcher_type") or "").strip().lower()
            params = (
                get_sandbox_launcher_params(launcher_type) if launcher_type else None
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("[remote_ws] read sandbox backend config failed: %s", exc)
            return None
        backend = resolve_plugin_backend(launcher_type, params)
        workspace = backend.workspace if backend is not None else None
        logger.info(
            "[remote_ws] launcher_type=%r remote_workspace=%r workspace=%r",
            launcher_type,
            backend.remote_workspace if backend is not None else None,
            workspace,
        )
        self._remote_workspace_resolved = True
        self._remote_workspace_value = workspace
        return workspace

    def _remote_sandbox_workspace(self) -> str | None:
        """远端工作区根：后端声明数据在载体内且沙箱开启时返回载体内路径，否则宿主语义。"""
        workspace = self._remote_workspace()
        if workspace is None:
            return None
        if not get_sandbox_runtime().get("enabled"):
            # 关闭时维持宿主语义；开关可运行时切换，故不进缓存。
            return None
        return workspace

    def _remote_skills_root(self) -> str | None:
        """沙箱技能的根目录：远端工作区下是工作区里的 ``skills``，其余载体返回 None。

        宿主挂载的载体里技能目录随宿主一起挂进去，路径与脑侧相同，由调用方沿用
        脑侧技能目录。
        """
        workspace = self._remote_workspace()
        if workspace is None:
            return None
        return f"{workspace}/skills"

    def _remote_sandbox_os_type(self) -> str | None:
        """远端沙箱工作区激活时返回 ``"linux"``，否则 ``None``（保持宿主平台）。

        供 prompt 环境身份注入使用：远端模式下 platform/shell 提示应描述沙箱
        （Linux），而非宿主机（如 Windows）。
        """
        return "linux" if self._remote_sandbox_workspace() else None


    def _create_sys_operation(
        self,
        *,
        project_dir_override: str | None = None,
        release_previous: bool = True,
    ) -> SysOperation | None:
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
        # 读盘用的本地 sysop 与 agent 沙箱 sysop 可能是两份：重建 agent 时不能
        # 把仍在用的 local 一并 release，否则 rail 会拿着已注销引用。
        local_keep_id: str | None = None
        if self._local_sys_operation is not None:
            local_keep_id = str(self._local_sys_operation.id)

        sys_operation = self._resolve_sys_operation(
            project_dir_override=project_dir_override,
        )
        if sys_operation is not None:
            self._retain_sys_operation(str(sys_operation.id))
            try:
                from jiuwenswarm.server.runtime.workspace.fs_quota_guard import (
                    install_write_quota_guard,
                )

                install_write_quota_guard(sys_operation)
            except Exception:  # noqa: BLE001
                logger.debug(
                    "[JiuWenSwarmDeepAdapter] install write quota guard failed",
                    exc_info=True,
                )

        to_release = [sid for sid in previously_retained if sid != local_keep_id]
        # agent 与 local 共用同一张卡时：新 retain 已加上，只丢掉上一轮那一票。
        same_card_as_local = (
            sys_operation is not None
            and local_keep_id is not None
            and str(sys_operation.id) == local_keep_id
        )
        prior_local_retain = (
            local_keep_id is not None
            and previously_retained.count(local_keep_id) >= 1
        )
        if same_card_as_local and prior_local_retain:
            to_release.append(local_keep_id)
        if release_previous:
            self._release_sys_operations(to_release)
        if sys_operation is not None:
            self._install_file_soft_delete()
        return sys_operation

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

        # 本地读盘 sysop 若已不在本 adapter retain 列表里，清掉缓存，避免下次
        # 误以为还能复用已注销实例。
        local = self._local_sys_operation
        if local is not None:
            local_id = str(getattr(local, "id", "") or "")
            if not local_id or local_id not in self._retained_sys_operation_ids:
                self._local_sys_operation = None

    def _resolve_sys_operation(
        self, *, project_dir_override: str | None = None
    ) -> SysOperation | None:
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
            sandbox_type = endpoint.get("type") or None
            launcher_type = endpoint.get("launcher_type") or None
            is_plugin_launcher = bool(launcher_type) and launcher_type != "pre_deploy"
            # box-server 端口运行时分配且可变, 优先取 runner 本轮存活的 endpoint,
            # 避免陈旧 url 钉进 isolation key 与 card base_url; 端口进 key 后,
            # 端口变 → 新 key → 新 card, 不被 registry 去重复用旧端口。
            # 仅 jiuwenbox 覆盖: get_owned_endpoint 与 sandbox.type 无关, 对其它
            # type 会误用 jiuwenbox 端点污染其 isolation key。runner 未 spawn
            # (冷启动窗口) / 进程死亡 / 非本 runner 拥有时返回 None, 回落 config。
            # 插件路径必须跳过该覆盖: 其 url 由 launch() 现场生成, 本地 runner
            # 与它无关。
            sandbox_url = endpoint.get("url") or None
            if sandbox_type == "jiuwenbox" and not is_plugin_launcher:
                try:
                    owned = JiuwenBoxRunner.instance().get_owned_endpoint()
                    if owned is not None:
                        sandbox_url = f"http://{owned[0]}:{owned[1]}"
                except Exception as exc:  # noqa: BLE001
                    logger.warning(
                        "[sandbox_lifecycle] resolve live sandbox endpoint from runner "
                        "failed, fall back to config/holder url: %s", exc,
                    )
            runtime = get_sandbox_runtime()
            launcher_params = (
                get_sandbox_launcher_params(launcher_type)
                if is_plugin_launcher
                else None
            )
            sandbox_project_dir = (
                project_dir_override or self._resolve_project_dir_for_sandbox()
            )
            # G.CTL.03：复合判断先收成变量。DLL 沙箱由运行时 Guard 接管，不创建
            # jiuwenbox sys_operation，也不打 create_sandbox 审计 UA；判据在 add
            # 成功后复用，避免两处条件漂移。
            # 插件路径没有预置 url，由 launcher_type 单独构成"沙箱目标"。
            has_sandbox_target = bool(sandbox_url) or is_plugin_launcher
            use_sandbox_sysop = bool(
                runtime.get("enabled")
                and not is_dll_sandbox_enabled()
                and has_sandbox_target
                and (sandbox_type or is_plugin_launcher)
            )
            sysop_card: SysOperationCard | None
            if use_sandbox_sysop:
                # 走 ``self.`` 而不是 ``JiuWenSwarmDeepAdapter.``——_create_sandbox_
                # sys_operation 已从 staticmethod 改成 instance method (要透传
                # ``self._is_code_agent``), 用类名直接调会绕过 MRO 把 Code 子类
                # 的 override (如果将来需要的话) 静默吃掉, 且 staticmethod 时代
                # 的 caller 风格不再适用。
                sysop_card = self._create_sandbox_sys_operation(
                    sandbox_url or "",
                    sandbox_type or "",
                    runtime=runtime,
                    project_dir=sandbox_project_dir,
                    launcher_type=launcher_type,
                    launcher_params=launcher_params,
                )
            else:
                if is_plugin_launcher:
                    # 配置了插件载体却仍走本地：明确告警，避免"以为在远端跑"。
                    logger.warning(
                        "[JiuWenSwarmDeepAdapter] sandbox.launcher_type=%r 已配置，"
                        "但当前走本地执行（enabled=%s, dll=%s, 有 url=%s, type=%r）；"
                        "插件载体不会被调用",
                        launcher_type,
                        bool(runtime.get("enabled")),
                        is_dll_sandbox_enabled(),
                        bool(sandbox_url),
                        sandbox_type,
                    )
                sysop_card = create_local_sysop_card()
            if sysop_card is None:
                logger.warning("[JiuWenSwarmDeepAdapter] add sys_operation failed: sysop_card is None")
                return None
            self._sys_operation_card = sysop_card
            if use_sandbox_sysop:
                self._sandbox_bound_workspace = (
                    str(sandbox_project_dir) if sandbox_project_dir else None
                )
            isolation_key_template = _sys_operation_isolation_key(sysop_card)
            registered_sys_operation = (
                _get_registered_sys_operation_by_isolation_key(
                    isolation_key_template
                )
            )
            if registered_sys_operation is not None:
                logger.info(
                    "[JiuWenSwarmDeepAdapter] reuse registered sys_operation: %s",
                    registered_sys_operation.id,
                )
                return registered_sys_operation

            result = Runner.resource_mgr.add_sys_operation(sysop_card)
            if result.is_err():
                registered_sys_operation = (
                    _get_registered_sys_operation_by_isolation_key(
                        isolation_key_template
                    )
                )
                if registered_sys_operation is not None:
                    logger.info(
                        "[JiuWenSwarmDeepAdapter] reuse registered sys_operation after add failure: %s",
                        registered_sys_operation.id,
                    )
                    return registered_sys_operation
                logger.warning("[JiuWenSwarmDeepAdapter] add sys_operation failed: %s", result.msg())
                return None
            # 仅在真正 add 成功（非复用）时打 create_sandbox UA
            if use_sandbox_sysop:
                from jiuwenswarm.common.audit_emit import emit_audit_ua
                from jiuwenswarm.common.audit_net import resolve_peer_ip

                emit_audit_ua(
                    SUBMDL="sandbox",
                    PROC="create_sandbox",
                    sandbox_type=sandbox_type,
                    DSTIP=resolve_peer_ip(sandbox_url),
                )
            return Runner.resource_mgr.get_sys_operation(sysop_card.id)
        except SandboxBackendConfigError:
            # 插件后端的配置有误且没有默认值可用：不在这里处理，让调用方看到具体是哪项
            # 配置写错了。下面的兜底会把它吞掉并返回 None，调用方只会看到
            # "sys_operation is not available"，排查时看不出是配置问题。
            raise
        except Exception as exc:
            # 插件载体路径的建卡失败不能只留一句泛化 warning（N15）：明确带上
            # launcher_type，便于区分"本地链路失败"与"插件配置/注册错误"。
            try:
                launcher_name = get_sandbox_launcher_type()
            except Exception:  # noqa: BLE001
                launcher_name = ""
            if launcher_name and launcher_name != "pre_deploy":
                logger.warning(
                    "[JiuWenSwarmDeepAdapter] add sys_operation failed "
                    "(launcher_type=%r): %s；插件载体不可用，本次没有沙箱 sysop",
                    launcher_name,
                    exc,
                )
            else:
                logger.warning(
                    "[JiuWenSwarmDeepAdapter] add sys_operation failed: %s", exc,
                )
            return None

    def _create_local_sys_operation(self) -> SysOperation | None:
        """只创建/复用本地 SysOperation，给读盘类 rail 用；与沙箱实例分离。"""
        _t0 = time.monotonic()
        cached = self._local_sys_operation
        if cached is not None:
            cached_id = str(getattr(cached, "id", "") or "")
            still_held = bool(
                cached_id and cached_id in self._retained_sys_operation_ids
            )
            still_registered = bool(
                cached_id
                and Runner.resource_mgr.get_sys_operation(cached_id) is not None
            )
            if still_held and still_registered:
                logger.info(
                    "[SandboxPerf] create_local_sys_operation: agent_id=%s reuse=1 "
                    "elapsed_ms=%.1f",
                    self._agent_id,
                    (time.monotonic() - _t0) * 1000,
                )
                return cached
            # 上一轮 recreate 已 release/unregister：丢掉脏缓存，下面重建。
            self._local_sys_operation = None
        existing = self._sys_operation
        if existing is not None and getattr(existing, "mode", None) == OperationMode.LOCAL:
            existing_id = str(getattr(existing, "id", "") or "")
            if existing_id and existing_id not in self._retained_sys_operation_ids:
                self._retain_sys_operation(existing_id)
            self._local_sys_operation = existing
            logger.info(
                "[SandboxPerf] create_local_sys_operation: agent_id=%s reuse_agent=1 "
                "elapsed_ms=%.1f",
                self._agent_id,
                (time.monotonic() - _t0) * 1000,
            )
            return existing
        try:
            work_dir = self._workspace_dir or str(get_agent_root_dir())
            logger.info(
                "[JiuWenSwarmDeepAdapter] create local-only sys_operation (work_dir=%s)",
                work_dir,
            )
            sysop_card = create_local_sysop_card(work_dir=work_dir)
            if sysop_card is None:
                logger.info(
                    "[SandboxPerf] create_local_sys_operation: agent_id=%s ok=0 "
                    "elapsed_ms=%.1f reason=card_none",
                    self._agent_id,
                    (time.monotonic() - _t0) * 1000,
                )
                return None
            isolation_key = _sys_operation_isolation_key(sysop_card)
            if isolation_key:
                registered = _get_registered_sys_operation_by_isolation_key(
                    isolation_key
                )
                if registered is not None:
                    self._retain_sys_operation(str(registered.id))
                    self._local_sys_operation = registered
                    logger.info(
                        "[SandboxPerf] create_local_sys_operation: agent_id=%s ok=1 "
                        "reuse_registered=1 elapsed_ms=%.1f",
                        self._agent_id,
                        (time.monotonic() - _t0) * 1000,
                    )
                    return registered
            result = Runner.resource_mgr.add_sys_operation(sysop_card)
            if result.is_err():
                registered = (
                    _get_registered_sys_operation_by_isolation_key(isolation_key)
                    if isolation_key
                    else None
                )
                if registered is not None:
                    self._retain_sys_operation(str(registered.id))
                    self._local_sys_operation = registered
                    return registered
                logger.warning(
                    "[JiuWenSwarmDeepAdapter] add local sys_operation failed: %s",
                    result.msg(),
                )
                logger.info(
                    "[SandboxPerf] create_local_sys_operation: agent_id=%s ok=0 "
                    "elapsed_ms=%.1f reason=add_err",
                    self._agent_id,
                    (time.monotonic() - _t0) * 1000,
                )
                return None
            sysop_obj = Runner.resource_mgr.get_sys_operation(sysop_card.id)
            if sysop_obj is not None:
                self._retain_sys_operation(str(sysop_obj.id))
            self._local_sys_operation = sysop_obj
            if sysop_obj is not None:
                try:
                    from jiuwenswarm.server.runtime.workspace.fs_quota_guard import (
                        install_write_quota_guard,
                    )

                    install_write_quota_guard(sysop_obj)
                except Exception:  # noqa: BLE001
                    logger.debug(
                        "[JiuWenSwarmDeepAdapter] install local write quota guard failed",
                        exc_info=True,
                    )
            logger.info(
                "[SandboxPerf] create_local_sys_operation: agent_id=%s ok=%s "
                "elapsed_ms=%.1f",
                self._agent_id,
                1 if sysop_obj is not None else 0,
                (time.monotonic() - _t0) * 1000,
            )
            return sysop_obj
        except Exception as exc:
            logger.warning(
                "[JiuWenSwarmDeepAdapter] create local sys_operation failed: %s", exc
            )
            logger.info(
                "[SandboxPerf] create_local_sys_operation: agent_id=%s ok=0 "
                "elapsed_ms=%.1f reason=exc",
                self._agent_id,
                (time.monotonic() - _t0) * 1000,
            )
            return None

    def _iter_adapter_rails(self) -> list[Any]:
        """收集 adapter 上持有的 rail 实例。"""
        rail_attrs = (
            "_filesystem_rail",
            "_skill_rail",
            "_stream_event_rail",
            "_task_execution_rail",
            "_task_planning_rail",
            "_context_assemble_rail",
            "_context_processor_rail",
            "_runtime_prompt_rail",
            "_response_prompt_rail",
            "_skill_protocol_prompt_rail",
            "_security_rail",
            "_memory_rail",
            "_external_memory_rail",
            "_heartbeat_rail",
            "_skill_evolution_rail",
            "_subagent_rail",
            "_disabled_tools_rail",
            "_permission_rail",
            "_avatar_rail",
            "_progressive_tool_rail",
            "_skill_authorization_rail",
            "_skill_active_state_rail",
            "_skill_sleep_rail",
            "_skill_credential_injection_rail",
            "_llm_retry_rail",
            "_skill_create_rail",
            "_ask_user_rail",
        )
        rails: list[Any] = []
        for attr in rail_attrs:
            rail = getattr(self, attr, None)
            if rail is not None:
                rails.append(rail)
        return rails


    def _apply_local_sysop_to_all_rails(self) -> None:
        """按 ``AGENT_FILE_READ_BACKEND`` 把读文件类 rail 切到本地 sysop。"""
        _t0 = time.monotonic()
        backend = get_agent_file_read_backend()
        if not agent_file_read_backend_is_local():
            logger.info(
                "[JiuWenSwarmDeepAdapter] AGENT_FILE_READ_BACKEND=%s, skip local "
                "sysop rail override (agent_id=%s)",
                backend,
                self._agent_id,
            )
            logger.info(
                "[SandboxPerf] apply_rail_sysop: agent_id=%s backend=%s skipped=1 "
                "elapsed_ms=%.1f",
                self._agent_id,
                backend,
                (time.monotonic() - _t0) * 1000,
            )
            return

        local_sysop = self._create_local_sys_operation()
        if local_sysop is None:
            logger.warning(
                "[JiuWenSwarmDeepAdapter] skip applying local sysop to rails: "
                "local sysop unavailable"
            )
            logger.info(
                "[SandboxPerf] apply_rail_sysop: agent_id=%s backend=%s skipped=1 "
                "elapsed_ms=%.1f",
                self._agent_id,
                backend,
                (time.monotonic() - _t0) * 1000,
            )
            return

        agent_sysop = self._sys_operation
        if self._instance is not None:
            deep_cfg = getattr(self._instance, "deep_config", None)
            if deep_cfg is not None and agent_sysop is not None:
                deep_cfg.sys_operation = agent_sysop

        rails: list[Any] = []
        if self._instance is not None:
            configured = getattr(self._instance, "configured_rails", None)
            if callable(configured):
                try:
                    rails.extend(configured() or [])
                except Exception as exc:  # noqa: BLE001
                    logger.warning(
                        "[JiuWenSwarmDeepAdapter] configured_rails() failed: %s", exc
                    )
        rails.extend(self._iter_adapter_rails())

        seen: set[int] = set()
        local_applied = 0
        sandbox_kept = 0
        for rail in rails:
            rid = id(rail)
            if rid in seen:
                continue
            seen.add(rid)
            if _is_sandbox_bound_rail(rail):
                if agent_sysop is not None and _set_rail_sys_operation(
                    rail, agent_sysop
                ):
                    sandbox_kept += 1
                continue
            if _set_rail_sys_operation(rail, local_sysop):
                local_applied += 1

        logger.info(
            "[JiuWenSwarmDeepAdapter] rail sysop: backend=%s local=%d sandbox_bound=%d "
            "(deep_config keeps agent sysop)",
            backend,
            local_applied,
            sandbox_kept,
        )
        logger.info(
            "[SandboxPerf] apply_rail_sysop: agent_id=%s backend=%s local=%d "
            "sandbox_bound=%d elapsed_ms=%.1f",
            self._agent_id,
            backend,
            local_applied,
            sandbox_kept,
            (time.monotonic() - _t0) * 1000,
        )

    def _rebind_late_read_rails_to_local(self) -> None:
        """把请求期才注册的读盘 rail 从沙箱通道切回本地。

        ``register_rail`` 会用 agent 自己的 sysop（留给写文件、跑命令）覆盖 rail。
        只换 rail 自己的通道，给今日/昨日日记这类只读。记忆工具手里那份通道
        仍跟沙箱，搜索和写入不离开沙箱。
        """
        if not agent_file_read_backend_is_local():
            return
        local_sysop = self._create_local_sys_operation()
        if local_sysop is None:
            return
        rebound: list[str] = []
        for rail in (
            self._context_assemble_rail,
            self._memory_rail,
            self._external_memory_rail,
        ):
            if rail is None or _is_sandbox_bound_rail(rail):
                continue
            if not _set_rail_sys_operation(rail, local_sysop):
                continue
            rebound.append(type(rail).__name__)
        if not rebound:
            return
        logger.info(
            "[SandboxPerf] late_read_rails local: agent_id=%s rails=%s",
            self._agent_id,
            ",".join(rebound),
        )

    async def _init_workspace_on_host(self) -> None:
        """在宿主机初始化工作区，避免沙箱 DirectoryBuilder 串行建目录。

        仅当 ``AGENT_FILE_READ_BACKEND=local``（默认）时执行。
        整段落盘丢 ``asyncio.to_thread``，避免堵事件循环。
        """
        _t0 = time.monotonic()
        backend = get_agent_file_read_backend()
        if not agent_file_read_backend_is_local():
            logger.info(
                "[SandboxPerf] init_workspace_on_host: agent_id=%s backend=%s "
                "skipped=1 reason=backend_sandbox elapsed_ms=%.1f",
                self._agent_id,
                backend,
                (time.monotonic() - _t0) * 1000,
            )
            return

        instance = self._instance
        if instance is None:
            return
        deep_cfg = getattr(instance, "deep_config", None)
        if deep_cfg is None:
            return
        if not getattr(deep_cfg, "auto_create_workspace", True):
            return
        workspace = getattr(deep_cfg, "workspace", None)
        if workspace is None:
            return

        root_path = getattr(workspace, "root_path", None) or self._workspace_dir
        if not root_path:
            return

        directories = list(getattr(workspace, "directories", None) or [])
        language = str(
            getattr(workspace, "language", None)
            or self._resolve_runtime_language()
            or "cn"
        )
        try:
            from jiuwenswarm.server.runtime.agent_adapter.workspace_host_init import (
                host_init_workspace_sync,
            )

            result = await asyncio.to_thread(
                host_init_workspace_sync,
                str(root_path),
                directories,
                language=language,
            )
            status = str((result or {}).get("status") or "")
            if status == "skipped_marker":
                logger.info(
                    "[SandboxPerf] init_workspace_on_host: agent_id=%s backend=%s "
                    "skipped=1 reason=marker_exists elapsed_ms=%.1f",
                    self._agent_id,
                    backend,
                    (time.monotonic() - _t0) * 1000,
                )
                return
            if status == "quota_exceeded":
                logger.warning(
                    "[JiuWenSwarmDeepAdapter] init_workspace_on_host blocked by quota: "
                    "agent_id=%s path=%s",
                    self._agent_id,
                    root_path,
                )
                raise RuntimeError("WORKSPACE_QUOTA_EXCEEDED")
            logger.info(
                "[SandboxPerf] init_workspace_on_host: agent_id=%s backend=%s ok=1 "
                "mode=%s dirs=%d elapsed_ms=%.1f path=%s",
                self._agent_id,
                backend,
                status,
                int((result or {}).get("dirs") or len(directories)),
                (time.monotonic() - _t0) * 1000,
                root_path,
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "[JiuWenSwarmDeepAdapter] init_workspace_on_host failed: %s",
                exc,
            )
            logger.info(
                "[SandboxPerf] init_workspace_on_host: agent_id=%s backend=%s ok=0 "
                "elapsed_ms=%.1f reason=exc",
                self._agent_id,
                backend,
                (time.monotonic() - _t0) * 1000,
            )


    async def _reconcile_sandbox(self, runtime: dict[str, Any]) -> bool:
        """首轮解析出真实工作区后的统一补丁入口，按载体的声明分流。

        ``runtime`` 是调用方拿到的当前沙箱运行时配置（deep 与 code 适配器各自取）。

        - 远端工作区的载体（脑手分离）：工作区在载体内，分槽不依赖宿主目录，策略由
          launcher 在 launch() 时决定，宿主工作区不参与，无需补丁。
        - 其余载体：热更策略（``apply_sandbox_runtime_patch`` 对本地 pre_deploy 生效）。
          其中宿主挂载的插件载体不支持运行时热更，还要按解析后的会话工作区重建
          沙箱实例（见 ``_sync_sandbox_workspace``）。

        返回是否已经「处理到位」：没有要做的事、或重建成功时为 ``True``；重建失败返回
        ``False``，调用方据此不推进完成标记，下一轮重试。
        """
        if self._remote_workspace() is not None:
            return True
        await self.apply_sandbox_runtime_patch(runtime, files_changed=True)
        return await self._sync_sandbox_workspace(self._sandbox_active_workspace_root)

    async def _reconcile_sandbox_for_workspace(self, host_workspace_root: str) -> None:
        """宿主工作区解析出来后补一次沙箱策略，成功后才推进完成标记。

        ``_sandbox_active_workspace_root`` 每轮都跟着本轮解析结果走（它表示会话当前
        的宿主工作区），但「补过了」这件事单独记在 ``_sandbox_reconciled_workspace``：
        重建失败（``_create_sys_operation`` 返回 None，或热更抛异常）时标记不推进，
        下一轮还会再试；否则宿主挂载的插件载体一直停在旧的项目目录上，工具 cwd 落在
        policy 之外且不再重试。
        """
        self._sandbox_active_workspace_root = host_workspace_root
        if host_workspace_root == getattr(self, "_sandbox_reconciled_workspace", None):
            # 这个工作区已经补过：不再重复打补丁。
            return
        if not get_sandbox_runtime().get("enabled"):
            # 沙箱关着：无需补丁；开启后由运行时配置变更路径装配。
            self._sandbox_reconciled_workspace = host_workspace_root
            return
        try:
            settled = await self._reconcile_sandbox(get_sandbox_runtime())
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "[%s] reconcile sandbox failed: %s", type(self).__name__, exc
            )
            return
        if settled:
            self._sandbox_reconciled_workspace = host_workspace_root

    def _rebind_sysop_on_rails(self, sysop: SysOperation) -> None:
        """把 sandbox-bound rails 的 sys_operation 引用切到新的 sysop。"""
        rails: list[Any] = []
        if self._instance is not None:
            deep_cfg = getattr(self._instance, "deep_config", None)
            if deep_cfg is not None:
                deep_cfg.sys_operation = sysop
            configured = getattr(self._instance, "configured_rails", None)
            if callable(configured):
                try:
                    rails.extend(configured() or [])
                except Exception as exc:  # noqa: BLE001
                    logger.warning(
                        "[JiuWenSwarmDeepAdapter] configured_rails() failed: %s", exc
                    )
        rails.extend(self._iter_adapter_rails())
        seen: set[int] = set()
        rebound = 0
        for rail in rails:
            rid = id(rail)
            if rid in seen or not _is_sandbox_bound_rail(rail):
                continue
            seen.add(rid)
            if not _set_rail_sys_operation(rail, sysop):
                continue
            # init-time 注册的工具（bash/fs/code/skill）在 ``init()`` 里捕获了旧
            # 的 ``sys_operation`` 引用（见 openjiuwen SysOperationRail.init /
            # SkillUseRail.init）；只调 ``set_sys_operation`` 不会重建这些工具实例，
            # 它们会继续打旧沙箱。这里按 uninit -> init 重放一遍，``add_ability``
            # 对 stateful 工具以 refresh 语义先摘旧再加新，天然处理同 id 残留 rebind。
            agent = self._instance
            uninit = getattr(rail, "uninit", None)
            init = getattr(rail, "init", None)
            if agent is not None and callable(uninit) and callable(init):
                try:
                    uninit(agent)
                    init(agent)
                except Exception as exc:  # noqa: BLE001
                    logger.warning(
                        "[JiuWenSwarmDeepAdapter] rebind rail %s re-init failed: %s",
                        type(rail).__name__,
                        exc,
                    )
            rebound += 1
        logger.info(
            "[JiuWenSwarmDeepAdapter] rebind sandbox sysop to rails: rebound=%d",
            rebound,
        )

    async def _sync_sandbox_workspace(self, workspace: str | None) -> bool:
        """宿主挂载的插件载体：会话工作区变化时重建 sandbox sysop。

        policy 在创建沙箱时下发给载体，插件路径又不支持运行时热更
        （``apply_sandbox_runtime_patch`` 直接跳过）；如果组卡时还没拿到
        会话工作区（回退成 agent 根），工具 cwd 会落在 policy 之外，被
        provider 判越界。这里在首轮 ``_update_runtime_config`` 解析出
        ``task_workspace`` 后重建一次，并释放旧 isolation key 的沙箱。
        远端工作区的载体不在这里处理：它的 workspace 不参与分槽或挂载。

        返回是否已经处理到位：没有要做的事、重建成功时为 ``True``；重建失败
        （``_create_sys_operation`` 返回 None）返回 ``False``，调用方据此下一轮重试。
        """
        if not workspace:
            return True
        card = self._sys_operation_card
        if card is None or card.mode != OperationMode.SANDBOX:
            return True
        launcher = card.gateway_config.launcher_config if card.gateway_config else None
        if launcher is None:
            return True
        launcher_type = str(
            getattr(launcher, "launcher_type", "") or ""
        ).strip().lower()
        if not launcher_type or launcher_type == "pre_deploy":
            return True
        if self._remote_workspace() is not None:
            return True
        if self._sandbox_bound_workspace == workspace:
            return True

        lock = self.__dict__.get("_sandbox_workspace_lock")
        if lock is None:
            lock = asyncio.Lock()
            self.__dict__["_sandbox_workspace_lock"] = lock
        async with lock:
            if self._sandbox_bound_workspace == workspace:
                return True
            old_sysop = self._sys_operation
            # 释放旧沙箱必须用"解析后的 isolation key"（SESSION 作用域的模板含
            # {session_id} 占位符，直接传模板会查不到 store 记录而漏释放）。
            # _sync_sandbox_workspace 运行在请求上下文内，session_id 已绑定，
            # 此时解析得到真实 key；解析失败回退模板（CUSTOM 作用域两者相同）。
            old_key = _resolved_sys_operation_isolation_key(old_sysop) or _sys_operation_isolation_key(card)
            logger.info(
                "[JiuWenSwarmDeepAdapter] rebuild sandbox sysop for workspace change: "
                "old=%r new=%r",
                self._sandbox_bound_workspace,
                workspace,
            )
            self._sandbox_active_workspace_root = str(workspace)
            new_sysop = self._create_sys_operation(
                project_dir_override=str(workspace),
                release_previous=False,
            )
            if new_sysop is None:
                logger.warning(
                    "[JiuWenSwarmDeepAdapter] rebuild sandbox sysop failed, "
                    "keep old workspace=%r",
                    self._sandbox_bound_workspace,
                )
                return False
            self._sys_operation = new_sysop
            self._sandbox_bound_workspace = str(workspace)
            self._rebind_sysop_on_rails(new_sysop)
            if old_sysop is not None and str(old_sysop.id) != str(new_sysop.id):
                self._release_sys_operations([str(old_sysop.id)])
            new_key = _resolved_sys_operation_isolation_key(new_sysop) or _sys_operation_isolation_key(
                self._sys_operation_card
            )
            if old_key and new_key and old_key != new_key:
                try:
                    from openjiuwen.core.sys_operation.sandbox.gateway.gateway import (
                        SandboxGateway,
                    )

                    response = await SandboxGateway.get_instance().release_sandbox(
                        old_key, on_stop="delete"
                    )
                    logger.info(
                        "[JiuWenSwarmDeepAdapter] released stale sandbox key=%r: %s",
                        old_key,
                        getattr(response, "message", ""),
                    )
                except Exception as exc:  # noqa: BLE001
                    logger.warning(
                        "[JiuWenSwarmDeepAdapter] release stale sandbox key=%r "
                        "failed: %s",
                        old_key,
                        exc,
                    )
        return True

    async def apply_sandbox_runtime_patch(
        self, runtime: dict[str, Any], *, files_changed: bool
    ) -> None:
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
            return

        launcher = card.gateway_config.launcher_config if card.gateway_config else None
        if launcher is None:
            logger.warning(
                "[JiuWenSwarmDeepAdapter] apply_sandbox_runtime_patch: missing launcher_config"
            )
            return

        # 插件载体路径不做运行时策略热更：policy 在 create 时下发给载体内的
        # jiuwenbox，且 SandboxLauncherConfig 没有 base_url 字段（下游对
        # launcher.base_url 的访问会 AttributeError）。
        launcher_type = str(
            getattr(launcher, "launcher_type", "pre_deploy") or "pre_deploy"
        ).strip().lower()
        if launcher_type and launcher_type != "pre_deploy":
            logger.info(
                "[JiuWenSwarmDeepAdapter] apply_sandbox_runtime_patch skipped: "
                "launcher_type=%r 为插件后端，运行时策略热更不支持"
                "（policy 在创建沙箱时下发；改配置需重启并回收旧沙箱）",
                launcher_type,
            )
            return

        sandbox_type = str(getattr(launcher, "sandbox_type", "") or "").strip().lower()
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
                    isolation_key = _sys_operation_isolation_key(card)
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
        extra["excluded_commands"] = list(runtime.get("excluded_commands") or [])
        extra["fallback_on_failure"] = bool(runtime.get("fallback_on_failure", False))
        shared_dir: str | None = None
        if is_enterprise() and self._workspace_dir:
            shared_dir = str(Path(self._workspace_dir).resolve().parent.parent)
        new_policy, upload_list = build_filesystem_policy(
            runtime.get("files") or {},
            project_dir=self._resolve_project_dir_for_sandbox(),
            is_code_agent=self._is_code_agent,
            startup_mode=get_jiuwenbox_startup_mode(),
            shared_dir=shared_dir,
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
            isolation_key = _sys_operation_isolation_key(card)
            if not launcher.base_url or not isolation_key:
                logger.warning(
                    "[JiuWenSwarmDeepAdapter] sandbox recreation skipped: "
                    "missing endpoint or isolation key; files policy change "
                    "was not applied to the existing sandbox"
                )
                return
            isolation = getattr(card.gateway_config, "isolation", None)
            scope = getattr(isolation, "container_scope", None)
            # Only CUSTOM has a fully resolved isolation key on the card.
            # SESSION templates still contain {session_id}; using one as a
            # shared-cache key could evict another session's sandbox.
            if getattr(scope, "value", scope) != "custom":
                logger.warning(
                    "[JiuWenSwarmDeepAdapter] sandbox recreation skipped: "
                    "only CUSTOM isolation scope is supported; files policy "
                    "change was not applied to the existing sandbox"
                )
                return
            try:
                from openjiuwen.extensions.sys_operation.sandbox.providers.jiuwenbox import (
                    build_jiuwenbox_shared_scope_key,
                    force_recreate_jiuwenbox_sandbox,
                )
            except Exception as exc:
                logger.warning(
                    "[JiuWenSwarmDeepAdapter] force_recreate_jiuwenbox_sandbox import "
                    "failed: %s",
                    exc,
                )
                return
            try:
                new_sandbox_id = await force_recreate_jiuwenbox_sandbox(
                    launcher.base_url,
                    shared_key=build_jiuwenbox_shared_scope_key(
                        str(launcher.base_url), str(isolation_key)
                    ),
                    policy=new_policy,
                    policy_mode=extra.get("policy_mode", "append"),
                    preserve_files_upload=upload_list,
                )
                extra["sandbox_id"] = new_sandbox_id
                logger.info(
                    "[JiuWenSwarmDeepAdapter] sandbox instance recreated: %s",
                    new_sandbox_id,
                )
            except Exception as exc:
                logger.warning(
                    "[JiuWenSwarmDeepAdapter] force_recreate_jiuwenbox_sandbox "
                    "failed: %s",
                    exc,
                )

    @staticmethod
    def _build_filesystem_rail() -> SysOperationRail | None:
        """Build SysOperationRail (bash swapped to FlashBashTool for PATH hardening).

        If the flash tools package (or its openjiuwen dependency chain) fails
        to import, fall back to the stock ``SysOperationRail`` so the agent
        still gets a working filesystem/shell toolset instead of ``None``.
        Only returns ``None`` when *both* the flash override and the stock
        rail fail to construct.
        """
        fs_rail: SysOperationRail | None = None
        try:
            from jiuwenswarm.agents.harness.flash.tools.flash_bash_tool import (
                FlashBashSysOperationRail,
            )

            fs_rail = FlashBashSysOperationRail()
            logger.info("[JiuWenSwarmDeepAdapter] SysOperationRail create success")
        except Exception as exc:
            logger.warning(
                "[JiuWenSwarmDeepAdapter] flash rail unavailable, "
                "falling back to stock SysOperationRail: %s",
                exc,
            )
            try:
                fs_rail = SysOperationRail()
                logger.info(
                    "[JiuWenSwarmDeepAdapter] stock SysOperationRail fallback "
                    "create success"
                )
            except Exception as fallback_exc:
                logger.warning(
                    "[JiuWenSwarmDeepAdapter] stock SysOperationRail "
                    "fallback also failed: %s",
                    fallback_exc,
                )
                fs_rail = None
        return fs_rail


    async def _load_active_packages(self) -> list[str]:
        """Load all active packages via load_harness_config.

        Called after agent instance is created to restore previously activated
        packages (skills, rails, tools) from harness-packages.json.

        Returns:
            List of loaded resource names.
        """
        if self._instance is None:
            return []

        config_paths = _get_active_package_config_paths()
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

    #: 是否向 SkillUseRail 注入沙箱技能元数据 provider。deep / code 为 True；flash 复用
    #: 同一个 ``_build_skill_rail``，但按设计不注入（flash 的技能选型只处理本地技能），
    #: 由 flash 适配器覆盖为 False。
    _remote_skill_provider_enabled: bool = True

    def _build_skill_rail(
        self,
        config: dict[str, Any],
        include_tools: bool = False,
        extra_skill_dir: str | None = None,
    ) -> SkillUseRail | None:
        """Build SkillUseRail."""
        try:
            from jiuwenswarm.server.runtime.skill.skill_manager import (
                apply_skill_refresh_env_defaults,
                enabled_skills_from_environ,
            )

            apply_skill_refresh_env_defaults()
            skill_mode = self._resolve_skill_mode(config)
            logger.info("[JiuWenSwarmDeepAdapter] current skill_mode: %s", skill_mode)
            skills_dirs = self._resolve_skill_dirs(extra_skill_dir)
            enabled_skills = self._enabled_skills
            if is_skill_prebuilt_tenant(self._agent_id, self._service_id) and enabled_skills is None:
                enabled_skills = []
            elif enabled_skills is None:
                # OfficeClaw tip path: ENABLED_SKILLS from sync_agents_configs.
                enabled_skills = enabled_skills_from_environ()
            skill_rail_kwargs: dict[str, Any] = dict(
                skills_dir=skills_dirs,
                skill_mode=skill_mode,
                include_tools=include_tools,
                disabled_skills=self._skill_manager.list_execution_disabled_skills()
                if self._skill_manager is not None
                else [],
            )
            if enabled_skills is not None:
                skill_rail_kwargs["enabled_skills"] = enabled_skills
            # 沙箱技能：扩展注册的元数据（name+description）经 provider 进入同一份技能
            # 列表（F_08）。远端工作区下技能目录是载体内工作区里的 skills（后端声明，
            # 即 <workspace>/skills），目录按「技能根目录 + 名称」推导；其余载体的技能
            # 目录在宿主上，沿用脑侧技能目录。
            try:
                from jiuwenswarm.server.runtime.skill.remote_skills import (
                    build_skill_meta_provider,
                )

                if self._remote_skill_provider_enabled:
                    skills_root = self._remote_skills_root() or (
                        skills_dirs[0] if skills_dirs else None
                    )
                    skill_meta_provider = (
                        build_skill_meta_provider(skills_root)
                        if skills_root
                        else None
                    )
                else:
                    skill_meta_provider = None
            except Exception:  # noqa: BLE001 — 沙箱技能装配失败不得影响本地技能
                logger.warning(
                    "[JiuWenSwarmDeepAdapter] skill meta provider build failed",
                    exc_info=True,
                )
                skill_meta_provider = None
            if skill_meta_provider is not None:
                skill_rail_kwargs["skill_meta_provider"] = skill_meta_provider
            try:
                skill_rail = SkillUseRail(**skill_rail_kwargs)
            except TypeError:
                skill_rail_kwargs.pop("enabled_skills", None)
                skill_rail = SkillUseRail(**skill_rail_kwargs)
            logger.info(
                "[JiuWenSwarmDeepAdapter] SkillUseRail create success skills_dirs=%s enabled=%s",
                skills_dirs,
                enabled_skills,
            )
        except Exception as exc:
            logger.warning("[JiuWenSwarmDeepAdapter] SkillUseRail create failed: %s", exc)
            skill_rail = None
        return skill_rail

    def _build_skill_authorization_rail(self):
        """Build SkillAuthorizationRail；rail 内部按实时 feature flag 惰性启停。

        engine 复用 PermissionInterruptRail 实例的引擎；skill_resolver 延迟读取
        最新 SkillUseRail（热更新/重建会替换 self._skill_rail，绑定构建期实例
        可能拿到未扫盘的旧实例导致 manifest_unresolved）；trust 判定用 rail 默认
        实现 + 企业预置目录快照；_refresh_skill_identity 在审批前按安装账本
        校准预置身份（0708 607aa6146）。
        """
        try:
            from openjiuwen.harness.rails.skills.skill_authorization_rail import (
                build_skill_registry_resolver,
            )
            from jiuwenswarm.agents.harness.common.rails.skill_authorization_rail import (
                SkillAuthorizationRail,
            )

            permission_rail = getattr(self, "_permission_rail", None)
            registry_resolver = build_skill_registry_resolver(
                # dev-stable SkillUseRail.skills_meta 是 property（0708 为方法）
                lambda: (
                    self._skill_rail.skills_meta
                    if self._skill_rail is not None
                    else []
                ),
                skill_dirs_provider=lambda: self._resolve_skill_dirs(),
            )

            def resolve_skill(skill_name: str):
                """目录由 SkillUseRail 解析，来源/版本由 workspace 账本补强。"""
                location = registry_resolver(skill_name)
                if location is None:
                    return None
                skill_dir, fallback_source, fallback_version = location
                try:
                    installation = next(
                        (
                            row
                            for row in self._skill_installation_snapshot()
                            if str(row.get("name") or "").strip() == skill_name
                        ),
                        None,
                    )
                except Exception:  # noqa: BLE001 — 账本异常时保留目录身份
                    logger.warning(
                        "[JiuWenSwarmDeepAdapter] resolve skill ledger identity failed "
                        "skill=%s",
                        skill_name,
                        exc_info=True,
                    )
                    installation = None
                if installation is None:
                    return location
                source = str(
                    installation.get("source_id")
                    or installation.get("source")
                    or installation.get("origin")
                    or fallback_source
                ).strip()
                version = str(
                    installation.get("version_id")
                    or installation.get("version")
                    or fallback_version
                    or ""
                ).strip()
                return skill_dir, source or fallback_source, version or None

            rail_kwargs = dict(
                permission_key=getattr(permission_rail, "permission_key", None),
                skill_resolver=resolve_skill,
                prebuilt_dirs_provider=self._prebuilt_skill_dirs_snapshot,
                # 脑手分离下沙箱技能由后端声明的技能根提供（插件/镜像预置），与
                # 内置技能同等可信：判 BUILTIN，可复用会话内批准。沙箱技能目录在
                # 载体内，永远落不进 builtin/prebuilt 的宿主路径，因此把技能根一并
                # 作为可信目录交给 trust 判定。
                builtin_dirs_provider=self._trusted_skill_dirs,
                skill_identity_refresher=self._refresh_skill_identity,
                config_provider=self._resolve_skill_authorization_base_config,
                session_config_merger=lambda config, session_id: (
                    merge_session_permissions_overlay(
                        config,
                        session_id=session_id,
                    )
                ),
                scene_bypass=lambda: bool(
                    TOOL_PERMISSION_CONTEXT.get() is not None
                    and TOOL_PERMISSION_CONTEXT.get().scene == "group_digital_avatar"
                ),
            )
            # 沙箱技能不携带权限声明：闸门读不到清单时按"无声明"放行（F_08）。
            rail = SkillAuthorizationRail(**rail_kwargs)
            self._bind_skill_permission_scope_resolver(permission_rail, rail)
            logger.info("[JiuWenSwarmDeepAdapter] SkillAuthorizationRail create success")
            return rail
        except Exception as exc:
            logger.warning(
                "[JiuWenSwarmDeepAdapter] SkillAuthorizationRail create failed: %s", exc
            )
            return None

    def _bind_skill_permission_scope_resolver(self, permission_rail, skill_rail) -> None:
        if permission_rail is None or skill_rail is None:
            return
        setter = getattr(permission_rail, "set_skill_scope_resolver", None)
        if not callable(setter):
            return

        def resolve_scope(ctx):
            # 权限 Rail 会被子 Agent 按引用继承；仅对所属 Agent 补齐缺失上下文，
            # 子 Agent 保留自己的授权链，不能回落到主 Agent 的作用域。
            owner = getattr(self, "_instance", None)
            if ctx.agent is None or owner is None:
                return None
            if ctx.agent is not owner and ctx.agent is not getattr(owner, "react_agent", None):
                return None
            return skill_rail.resolve_scope(ctx)

        setter(resolve_scope)
        skill_rail.set_permission_key_resolver(permission_rail.permission_baseline_key_for)

    def _skill_rail_session_id(self) -> str | None:
        """Session id bound into skill rails for session-scoped adapters.

        OfficeClaw runs one DeepAgent per session; tool callbacks often lack
        ``conversation_id`` on ``ToolCallInputs``, so rails must carry the real
        ``officeclaw_…`` id instead of falling back to ``default``.
        Prefer ``_parent_session_id`` whenever set (not only when the scoped
        flag is already True) so early rail builds cannot miss the id.
        """
        sid = str(self._parent_session_id or "").strip()
        if sid:
            return sid
        if not self._is_session_scoped_adapter:
            return None
        return None

    def _build_skill_active_state_rail(
        self, config: dict[str, Any] | None = None
    ) -> SkillActiveStateRail | None:
        try:
            from jiuwenswarm.common.utils import get_agent_sessions_dir
            from jiuwenswarm.server.runtime.tenant_context import get_bound_agent_root

            if get_bound_agent_root() is not None:
                sessions_root = get_agent_sessions_dir()
            else:
                # Prewarm/standalone callers may have no bound filesystem paths.
                sessions_root = Path(self._workspace_dir).parent / "sessions"
            # CR-3b：react.skill_stale_invoke_limit 可配置（缺失用默认 5，
            # <=0 禁用兜底），否则生产装配点恒为默认值不可调。
            stale_invoke_limit = resolve_stale_invoke_limit(config)
            rail = SkillActiveStateRail(
                session_id=self._skill_rail_session_id(),
                stale_invoke_limit=stale_invoke_limit,
                sessions_root=sessions_root,
            )
            display_limit = (
                stale_invoke_limit
                if stale_invoke_limit is not None
                else SkillActiveStateRail.DEFAULT_STALE_INVOKE_LIMIT
            )
            logger.info(
                "[%s] SkillActiveStateRail create success "
                "(session_id=%s stale_invoke_limit=%s)",
                type(self).__name__,
                self._skill_rail_session_id() or "-",
                display_limit,
            )
            return rail
        except Exception as exc:
            logger.warning(
                "[JiuWenSwarmDeepAdapter] SkillActiveStateRail create failed: %s",
                exc,
            )
            return None


    def _resolve_skill_sleep_skills_dirs(self) -> list[Path]:
        """All registered skills dirs, so sleep finds each skill where it lives."""
        dirs = [Path(d) for d in self._resolve_skill_dirs() if str(d or "").strip()]
        return dirs or [get_agent_skills_dir()]

    def _resolve_skill_sleep_state_dir(self, sleep_cfg: dict[str, Any]) -> Path:
        raw = str(sleep_cfg.get("state_dir") or "").strip()
        if raw:
            return Path(raw).expanduser()
        root = Path(self._workspace_dir) if self._workspace_dir else get_agent_workspace_dir()
        return root / ".skill_sleep"

    def _build_skill_sleep_rail(self, config: dict[str, Any]) -> SkillSleepRail | None:
        """Build SkillSleepRail; per-skill selfEvolution gating happens in the runner."""
        try:
            sleep_cfg = get_skill_sleep_config(config)
            state_dir = self._resolve_skill_sleep_state_dir(sleep_cfg)
            counter = SkillCallCounter(state_dir / "call_counts.json")
            skills_dirs = self._resolve_skill_sleep_skills_dirs()
            runner = SkillSleepRunner(
                counter=counter,
                trajectory_dir=_resolve_skill_sleep_traces_dir(),
                skills_base_dir=skills_dirs,
                state_dir=state_dir,
                backend=str(sleep_cfg.get("backend") or "model"),
                gate_mode=str(sleep_cfg.get("gate_mode") or "on"),
                rubric_synthesis=str(sleep_cfg.get("rubric_synthesis") or "off"),
                on_task_created=self._track_skill_sleep_task,
                model_provider=self._skill_sleep_model_spec,
                skills_dirs_provider=self._resolve_skill_sleep_skills_dirs,
                on_published=_push_skill_sleep_published,
                on_suggest=_push_skill_sleep_suggest,
            )
            rail = SkillSleepRail(
                counter=counter,
                runner=runner,
                call_threshold=get_skill_sleep_call_threshold(config),
                last_skills_path=state_dir / "last_skills.json",
            )
            logger.info(
                "[JiuWenSwarmDeepAdapter] SkillSleepRail create success "
                "threshold=%s trajectory=%s skills=%s state=%s",
                rail.call_threshold,
                _resolve_skill_sleep_traces_dir(),
                ";".join(str(d) for d in skills_dirs),
                state_dir,
            )
            traces_dir = _resolve_skill_sleep_traces_dir()
            if not traces_dir.exists():
                logger.warning(
                    "[JiuWenSwarmDeepAdapter] SkillSleepRail trajectory dir %s does not "
                    "exist yet; sleep cycles are skipped until traces are exported "
                    "(check agent_observability file exporter)",
                    traces_dir,
                )
            return rail
        except Exception as exc:
            logger.warning(
                "[JiuWenSwarmDeepAdapter] SkillSleepRail create failed: %s",
                exc,
            )
            return None


    def _skill_sleep_model_spec(self) -> SleepModelSpec | None:
        """Resolve the sleep-training model from the main conversation config.

        ``evolution.skill_sleep.model_name`` / ``model_tier`` override the
        adapter default. Returns None (env fallback) when no model is set.
        """
        if self._model is None:
            return None
        sleep_cfg = get_skill_sleep_config(self._config_cache)
        model, _ = self._resolve_model(
            model_name=str(sleep_cfg.get("model_name") or ""),
            model_tier=str(sleep_cfg.get("model_tier") or ""),
        )
        request_config = model.model_config
        model_name = str(
            getattr(request_config, "model_name", "")
            or getattr(request_config, "model", "")
            or self._default_model_name
            or ""
        )
        return SleepModelSpec(
            client_config=model.model_client_config,
            request_config=request_config,
            model_name=model_name,
        )

    def _forget_skill_sleep_session(
        self, session_id: str, adapter: "JiuWenSwarmDeepAdapter | None" = None
    ) -> None:
        """Drop SkillSleepRail per-session state held by this and *adapter*."""
        if not session_id:
            return
        rails: dict[int, Any] = {}
        for rail in (
            getattr(self, "_skill_sleep_rail", None),
            getattr(adapter, "_skill_sleep_rail", None),
        ):
            if rail is not None:
                rails[id(rail)] = rail
        for rail in rails.values():
            try:
                rail.forget_session(session_id)
            except Exception:
                logger.warning(
                    "[JiuWenSwarmDeepAdapter] SkillSleepRail forget_session failed: "
                    "session_id=%s",
                    session_id,
                    exc_info=True,
                )

    def _track_skill_sleep_task(self, task: asyncio.Task) -> None:
        """Track background sleep tasks with the adapter without watcher teardown."""
        sleep_tasks = getattr(self, "_skill_sleep_tasks", None)
        if sleep_tasks is None:
            sleep_tasks = set()
            self._skill_sleep_tasks = sleep_tasks
        sleep_tasks.add(task)
        watcher_tasks = getattr(self, "_evolution_watcher_tasks", None)
        if watcher_tasks is None:
            watcher_tasks = set()
            self._evolution_watcher_tasks = watcher_tasks
        watcher_tasks.add(task)
        task.add_done_callback(self._on_skill_sleep_task_done)

    def _start_evolution_watcher(
        self,
        rid: str,
        cid: str,
        session_id: str,
    ) -> asyncio.Task | None:
        """Start a passive-evolution watcher owned by channel and session.

        Permission-approved continuation streams use a new request-id. When that
        continuation reaches stream completion, this method supersedes the old
        paused request's watcher instead of leaving its idle timer running until
        timeout. Ownership is scoped to ``(channel_id, session_id)``. Supersession
        stops only the old watcher; it does not cancel the shared rail's pending
        evolution work, which may still be serving unrelated sessions.
        """
        if self._skill_evolution_rail is None:
            return None

        key = (str(cid), str(session_id))
        watchers = getattr(self, "_evolution_watchers", None)
        if watchers is None:
            watchers = {}
            self._evolution_watchers = watchers
        old_task = watchers.get(key)
        if old_task is not None and not old_task.done():
            # The flag is read by the watcher's cancellation handler. A route
            # handoff must not call ``cancel_pending_evolution()`` because that
            # SDK method cancels all background tasks on the shared rail.
            old_task._evolution_watcher_graceful = True  # pylint: disable=protected-access
            old_task.cancel()

        task = asyncio.create_task(self._watch_evolution_and_push(rid, cid, session_id))
        watchers[key] = task
        task.add_done_callback(self._on_evolution_watcher_done)
        watcher_tasks = getattr(self, "_evolution_watcher_tasks", None)
        if watcher_tasks is None:
            watcher_tasks = set()
            self._evolution_watcher_tasks = watcher_tasks
        watcher_tasks.add(task)
        return task

    async def _cancel_evolution_watchers(self) -> None:
        """Cancel adapter-owned passive-evolution watcher tasks.

        ``_evolution_watcher_tasks`` is also used to keep SkillSleep background
        tasks referenceable. Those tasks retain their runner-owned lifecycle and
        must not be cancelled as a side effect of watcher teardown.
        """
        watchers = getattr(self, "_evolution_watchers", None)
        if not isinstance(watchers, dict):
            return
        tasks = set(watchers.values())
        for task in tasks:
            if not task.done():
                task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
            for task in tasks:
                watcher_tasks = getattr(self, "_evolution_watcher_tasks", None)
                if isinstance(watcher_tasks, set):
                    watcher_tasks.discard(task)
        watchers.clear()

    def _on_skill_sleep_task_done(self, task: asyncio.Task) -> None:
        """Discard a completed SkillSleep task and log unexpected failures."""
        sleep_tasks = getattr(self, "_skill_sleep_tasks", None)
        if isinstance(sleep_tasks, set):
            sleep_tasks.discard(task)
        watcher_tasks = getattr(self, "_evolution_watcher_tasks", None)
        if isinstance(watcher_tasks, set):
            watcher_tasks.discard(task)
        try:
            task.result()
        except asyncio.CancelledError:
            return
        except Exception as exc:
            logger.warning(
                "[JiuWenSwarmDeepAdapter] SkillSleep background task exception: %s",
                exc,
            )

    async def _unconfigure_skill_sleep_rail(self) -> None:
        """Unmount SkillSleep and stop sleep work when evolution is disabled."""
        rail = getattr(self, "_skill_sleep_rail", None)
        tasks = getattr(self, "_skill_sleep_tasks", None)
        if rail is None and not tasks:
            return

        pending = set(tasks or set())
        for task in pending:
            if not task.done():
                task.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)

        if rail is not None:
            if self._instance is None:
                self._skill_sleep_rail = None
                return
            unregister = getattr(self._instance, "unregister_rail", None)
            if not callable(unregister):
                return
            try:
                await unregister(rail)
            except Exception as exc:
                logger.warning(
                    "[JiuWenSwarmDeepAdapter] SkillSleepRail unregister failed: %s",
                    exc,
                )
                return
        self._skill_sleep_rail = None

    async def _reconcile_skill_sleep_rail(self) -> None:
        """Register SkillSleepRail when it is not mounted yet."""
        if self._instance is None or self._skill_sleep_rail is not None:
            return
        rail = self._build_skill_sleep_rail(self._config_cache)
        if rail is None:
            logger.info(
                "[JiuWenSwarmDeepAdapter] SkillSleepRail build returned None; skip register"
            )
            return
        try:
            await self._instance.register_rail(rail)
        except Exception as exc:
            logger.warning(
                "[JiuWenSwarmDeepAdapter] SkillSleepRail register failed: %s",
                exc,
            )
            return
        self._skill_sleep_rail = rail
        logger.info("[JiuWenSwarmDeepAdapter] SkillSleepRail registered")

    def _build_skill_credential_injection_rail(
        self,
        config: dict[str, Any],
    ) -> SkillCredentialInjectionRail | None:
        try:
            skill_envs = coalesce_skill_envs(config.get("skill_envs"), None)
            rail = SkillCredentialInjectionRail(
                skill_envs=skill_envs,
                preset_session_id=self._skill_rail_session_id(),
            )
            logger.info(
                "[%s] SkillCredentialInjectionRail create success "
                "(skills=[%s], session_id=%s)",
                type(self).__name__,
                ", ".join(skill_envs.keys()) if skill_envs else "",
                self._skill_rail_session_id() or "-",
            )
            return rail
        except Exception as exc:
            logger.warning(
                "[JiuWenSwarmDeepAdapter] SkillCredentialInjectionRail create failed: %s",
                exc,
            )
            return None

    def _build_skill_evolution_rail(self, config: dict[str, Any]) -> SkillEvolutionRail | None:
        """Build SkillEvolutionRail.

        Product contract: while the rail is mounted, generated experiences always
        persist (``rail.auto_save=True``). Automatic version merge after
        persistence is gated per-skill by ``resolve_skill_evolution_action``
        (``selfEvolution=auto`` only).
        """
        if not get_skill_evolution_enabled(config):
            return None
        from openjiuwen.extensions.observability.demand import (
            get_trajectory_span_processor,
        )

        try:
            evolution_triggers = get_passive_skill_evolution_triggers(config)
            model_name = self._default_model_name or config.get("model_name", "gpt-4")
            skill_evolution_rail = SkillEvolutionRail(
                skills_dir=self._resolve_skill_dirs(),
                llm=self._model,
                model=model_name,
                review_runtime=EvolutionReviewRuntime(),
                review_trigger=evolution_triggers["review_trigger"],
                signal_trigger=evolution_triggers["signal_trigger"],
                auto_save=True,
                disabled_skills=merge_evolution_disabled_skills(
                    self._skill_manager.list_execution_disabled_skills()
                ),
                trajectory_span_processor=get_trajectory_span_processor(),
            )
            self._skill_evolution_rail = skill_evolution_rail
            logger.info("[JiuWenSwarmDeepAdapter] SkillEvolutionRail create success")
        except Exception as exc:
            logger.warning("[JiuWenSwarmDeepAdapter] SkillEvolutionRail create failed: %s", exc)
            skill_evolution_rail = None
        return skill_evolution_rail

    def _ttse_bank_path(self) -> str:
        """FACT/TIP bank shared with expert-team mode; not a user knob.

        Uses ``self._workspace_dir`` (same tenant root as memory rails). On the
        standard ``service_*/agent_*/agent/jiuwenclaw_workspace`` layout this is
        ``service_*/.ttse/bank.json``, so single-agent and team write one file.
        Sync and reload do not bind ``_TENANT_JIUWENCLAW_WS_CV``, so
        :func:`get_agent_workspace_dir` would fall back to the default-tenant
        workspace and pick the wrong service.
        """
        from jiuwenswarm.common.config import resolve_shared_ttse_bank

        root = Path(self._workspace_dir) if self._workspace_dir else get_agent_workspace_dir()
        return str(resolve_shared_ttse_bank(root))

    def _resolved_ttse_config(self, config: dict[str, Any] | None = None) -> dict[str, Any]:
        """User yaml ``react.ttse`` plus adapter cache (runtime cache wins).

        File yaml supplies defaults. The adapter cache / passed config overlays
        it so a runtime ``enabled: false`` is not clobbered by the on-disk
        default. ``store_path`` is not a user setting; the bank is always under
        workspace. FACT/TIP disclosure is always catalog + ``ttse_consult``.
        """
        return _merge_ttse_config(config if config is not None else self._config_cache)


    def _build_ttse_rail(self, config: dict[str, Any]) -> Any | None:
        """Build TTSERail for FACT/TIP dual-track self-evolution.

        Returns None when agent-core lacks TTSE, construction fails, or
        the feature is unavailable. Does not register the rail.
        """
        if TTSERail is None or TTSEConfig is None:
            logger.warning(
                "[JiuWenSwarmDeepAdapter] TTSERail unavailable: agent-core missing ttse"
            )
            return None
        try:
            from openjiuwen.core.memory.lite.embeddings import OpenAICompatibleEmbeddingProvider

            ttse_cfg = self._resolved_ttse_config(config)
            store_path = self._ttse_bank_path()
            evolve_enabled = coerce_config_bool(ttse_cfg.get("evolve_enabled"), True)
            inject_enabled = coerce_config_bool(ttse_cfg.get("inject_enabled"), True)
            trajectory_export_enabled = coerce_config_bool(
                ttse_cfg.get("trajectory_export_enabled"), False
            )
            trajectory_export_path = str(ttse_cfg.get("trajectory_export_path") or "").strip()
            dream_enabled = coerce_config_bool(ttse_cfg.get("dream_enabled"), True)
            try:
                dream_interval = int(ttse_cfg.get("dream_interval", 50))
            except (TypeError, ValueError):
                dream_interval = 50
            try:
                dream_min_hours = float(ttse_cfg.get("dream_min_hours", 24.0))
            except (TypeError, ValueError):
                dream_min_hours = 24.0
            try:
                dream_ttl_days = int(ttse_cfg.get("dream_ttl_days", 90))
            except (TypeError, ValueError):
                dream_ttl_days = 90
            consult_top_k, consult_retrieve_mode = _ttse_consult_knobs(ttse_cfg)
            try:
                consult_rrf_k = int(ttse_cfg.get("consult_rrf_k", 60) or 60)
            except (TypeError, ValueError):
                consult_rrf_k = 60
            logger.info(
                "[JiuWenSwarmDeepAdapter] TTSEConfig: store_path=%s evolve_enabled=%s "
                "inject_enabled=%s trajectory_export_enabled=%s dream_enabled=%s "
                "dream_interval=%s dream_min_hours=%s dream_ttl_days=%s",
                store_path,
                evolve_enabled,
                inject_enabled,
                trajectory_export_enabled,
                dream_enabled,
                dream_interval,
                dream_min_hours,
                dream_ttl_days,
            )
            emb_cfg = get_ttse_embedding_config({"react": {"ttse": ttse_cfg}})
            embedding = None
            if emb_cfg:
                embedding = OpenAICompatibleEmbeddingProvider(
                    api_key=emb_cfg["api_key"],
                    base_url=emb_cfg["base_url"],
                    model=emb_cfg["model"],
                )
            from openjiuwen.extensions.observability.demand import (
                get_trajectory_span_processor,
            )

            trajectory_span_processor = get_trajectory_span_processor()
            if trajectory_span_processor is None:
                logger.warning(
                    "[JiuWenSwarmDeepAdapter] TTSERail create skipped: "
                    "TrajectorySpanProcessor unavailable"
                )
                return None
            # TTSERail defaults to SignalBasedSuccessDetector(llm=..., model=..., config=...).
            # Do not construct the detector without those required kwargs.
            ttse_rail = TTSERail(
                llm=self._model,
                model=self._default_model_name or config.get("model_name", "gpt-4"),
                ttse_config=TTSEConfig(
                    store_path=store_path,
                    evolve_enabled=evolve_enabled,
                    inject_enabled=inject_enabled,
                    trajectory_export_enabled=trajectory_export_enabled,
                    trajectory_export_path=trajectory_export_path,
                    embedding=embedding,
                    dream_enabled=bool(dream_enabled),
                    dream_interval=dream_interval,
                    dream_min_hours=dream_min_hours,
                    dream_ttl_days=dream_ttl_days,
                    consult_top_k=consult_top_k,
                    consult_retrieve_mode=consult_retrieve_mode,
                    consult_rrf_k=consult_rrf_k,
                ),
                trajectory_span_processor=trajectory_span_processor,
            )
            logger.info(
                "[JiuWenSwarmDeepAdapter] TTSERail create success, "
                "store_path=%s evolve_enabled=%s inject_enabled=%s has_embedding=%s",
                store_path,
                evolve_enabled,
                inject_enabled,
                embedding is not None,
            )
        except Exception as exc:
            logger.warning("[JiuWenSwarmDeepAdapter] TTSERail create failed: %s", exc)
            ttse_rail = None
        return ttse_rail

    def _sync_ttse_rail_config(self, config: dict[str, Any] | None = None) -> None:
        """Refresh live TTSERail flags/store from current react.ttse (no remount)."""
        rail = self._ttse_rail
        if rail is None:
            return
        ttse_cfg = self._resolved_ttse_config(config)
        store_path = self._ttse_bank_path()
        evolve_enabled = coerce_config_bool(ttse_cfg.get("evolve_enabled"), True)
        inject_enabled = coerce_config_bool(ttse_cfg.get("inject_enabled"), True)
        trajectory_export_enabled = coerce_config_bool(
            ttse_cfg.get("trajectory_export_enabled"), False
        )
        trajectory_export_path = str(ttse_cfg.get("trajectory_export_path") or "").strip()
        apply_config = getattr(rail, "apply_runtime_config", None)
        if callable(apply_config):
            # Older agent-core apply_runtime_config only accepts store/evolve/inject.
            # Trajectory export flags are synced via _ttse_config below.
            apply_config(
                store_path=store_path,
                evolve_enabled=evolve_enabled,
                inject_enabled=inject_enabled,
            )
        cfg_obj = getattr(rail, "_ttse_config", None)
        if cfg_obj is not None:
            cfg_obj.trajectory_export_enabled = trajectory_export_enabled
            cfg_obj.trajectory_export_path = trajectory_export_path
            consult_top_k, consult_retrieve_mode = _ttse_consult_knobs(ttse_cfg)
            for attr, value in (
                ("consult_top_k", consult_top_k),
                ("consult_retrieve_mode", consult_retrieve_mode),
            ):
                if hasattr(cfg_obj, attr):
                    setattr(cfg_obj, attr, value)
            store = getattr(rail, "_ttse_store", None)
            store_cfg = getattr(store, "_config", None) if store is not None else None
            if store_cfg is not None and store_cfg is not cfg_obj:
                if hasattr(store_cfg, "consult_top_k"):
                    store_cfg.consult_top_k = consult_top_k
                if hasattr(store_cfg, "consult_retrieve_mode"):
                    store_cfg.consult_retrieve_mode = consult_retrieve_mode
            emb_cfg = get_ttse_embedding_config({"react": {"ttse": ttse_cfg}})
            embedding = None
            if emb_cfg:
                from openjiuwen.core.memory.lite.embeddings import (
                    OpenAICompatibleEmbeddingProvider,
                )

                embedding = OpenAICompatibleEmbeddingProvider(
                    api_key=emb_cfg["api_key"],
                    base_url=emb_cfg["base_url"],
                    model=emb_cfg["model"],
                )
            if embedding is not None:
                if store is not None:
                    attach = getattr(store, "attach_embedding", None)
                    if callable(attach):
                        attach(embedding)
                if hasattr(cfg_obj, "embedding"):
                    cfg_obj.embedding = embedding
        else:
            logger.debug(
                "[JiuWenSwarmDeepAdapter] TTSERail._ttse_config missing; "
                "trajectory export flags not synced"
            )
        logger.info(
            "[JiuWenSwarmDeepAdapter] TTSERail config synced: "
            "store_path=%s evolve_enabled=%s inject_enabled=%s "
            "trajectory_export_enabled=%s",
            store_path,
            evolve_enabled,
            inject_enabled,
            trajectory_export_enabled,
        )

    async def _ensure_ttse_rail_registered(self) -> None:
        """Build and register TTSERail when missing; else refresh flags from yaml."""
        if self._instance is None:
            return
        if self._ttse_rail is not None:
            self._sync_ttse_rail_config(self._config_cache)
            return
        rail = self._build_ttse_rail(self._config_cache)
        if rail is None:
            return
        await self._instance.register_rail(rail)
        self._ttse_rail = rail
        logger.info("[JiuWenSwarmDeepAdapter] TTSERail registered for agent mode")

    async def _unconfigure_ttse_rail(self) -> None:
        """Unregister TTSERail if it is currently mounted."""
        rail = self._ttse_rail
        self._ttse_rail = None
        if self._instance is None or rail is None:
            return
        unregister = getattr(self._instance, "unregister_rail", None)
        if not callable(unregister):
            return
        try:
            await unregister(rail)
            logger.info("[JiuWenSwarmDeepAdapter] TTSERail unregistered")
        except Exception as exc:
            logger.warning("[JiuWenSwarmDeepAdapter] TTSERail unregister failed: %s", exc)

    def _active_evolution_rail_needs_rebuild(
        self,
        *,
        resolved_language: str,
        evolution_triggers: dict[str, bool],
    ) -> bool:
        """True when the cached rail cannot be reused for the requested config.

        openjiuwen's ``configure_skill_evolution_runtime`` rejects in-place
        trigger/language changes (``Evolution rail config mismatch``). Rebuild
        before configure whenever the cached rail disagrees, so session.prepare
        vs first-chat config drift (OA.05000090 field cases) recovers instead of
        failing every request.
        """
        rail = self._skill_evolution_rail
        if rail is None:
            return False
        if getattr(rail, "_language", None) != resolved_language:
            return True
        if getattr(rail, "signal_trigger", None) != evolution_triggers["signal_trigger"]:
            return True
        if getattr(rail, "review_trigger", None) != evolution_triggers["review_trigger"]:
            return True
        return False

    async def _ensure_active_evolution_rails_registered(self) -> None:
        """Configure, register, and cache single-agent skill evolution rails."""
        if self._instance is None:
            return

        resolved_language = self._resolve_runtime_language()
        evolution_triggers = get_passive_skill_evolution_triggers(self._config_cache)
        if self._active_evolution_rail_needs_rebuild(
            resolved_language=resolved_language,
            evolution_triggers=evolution_triggers,
        ):
            await self._unconfigure_active_evolution_rails()

        disabled_skills = merge_evolution_disabled_skills(
            self._skill_manager.list_execution_disabled_skills()
            if self._skill_manager is not None
            else []
        )
        from openjiuwen.extensions.observability.demand import (
            get_trajectory_span_processor,
        )

        configure_kwargs = {
            "skills_dir": self._resolve_skill_dirs(),
            "llm": self._model,
            "model": self._default_model_name
            or self._config_cache.get("model_name", "gpt-4"),
            "review_trigger": evolution_triggers["review_trigger"],
            "signal_trigger": evolution_triggers["signal_trigger"],
            "auto_save": True,
            "disabled_skills": disabled_skills,
            "language": resolved_language,
            "trajectory_span_processor": get_trajectory_span_processor(),
        }
        try:
            await configure_skill_evolution_runtime(self._instance, **configure_kwargs)
        except RuntimeError as exc:
            # Safety net when cached refs are stale but the agent still holds a
            # rail with a different trigger/language (mismatch text from
            # openjiuwen.harness.rails.evolution.configuration).
            if "Evolution rail config mismatch" not in str(exc):
                raise
            logger.warning(
                "[JiuWenSwarmDeepAdapter] evolution rail config mismatch; "
                "unconfiguring and retrying once: %s",
                exc,
            )
            await self._unconfigure_active_evolution_rails()
            await configure_skill_evolution_runtime(self._instance, **configure_kwargs)
        self._refresh_active_evolution_rail_refs()
        if self._skill_evolution_rail is not None:
            sync_evolution_disabled_skills(self._skill_evolution_rail, disabled_skills)
            _set_skill_evolution_triggers(
                self._skill_evolution_rail,
                review_trigger=evolution_triggers["review_trigger"],
                signal_trigger=evolution_triggers["signal_trigger"],
            )
            logger.info(
                "[JiuWenSwarmDeepAdapter] SkillEvolutionRail configured "
                "(review_trigger=%s, signal_trigger=%s)",
                evolution_triggers["review_trigger"],
                evolution_triggers["signal_trigger"],
            )

    async def _ensure_active_evolution_rails_registered_best_effort(self) -> None:
        """Mount evolution rails without letting a failure abort the chat turn.

        Skill evolution is auxiliary to answering the user. A rail that cannot
        be mounted is degraded (no evolution this turn) rather than fatal. Any
        partially mounted rail is torn down so the next reconcile starts clean
        instead of hitting a half-registered stack. Explicit requests such as
        the ``/evolve`` slash command keep calling the raising variant.
        """
        try:
            await self._ensure_active_evolution_rails_registered()
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "[JiuWenSwarmDeepAdapter] skill evolution rail register failed; "
                "continuing this turn without it: %s",
                exc,
            )
            try:
                await self._unconfigure_active_evolution_rails()
            except Exception as cleanup_exc:  # noqa: BLE001
                logger.warning(
                    "[JiuWenSwarmDeepAdapter] skill evolution rail cleanup after "
                    "register failure failed: %s",
                    cleanup_exc,
                )

    async def refresh_enabled_skills_from_db(self) -> bool:
        """workspace Skill 状态变更后刷新启用集并热替换 ``SkillUseRail``。

        Returns:
            True when the allow-list is up to date (refreshed or not applicable);
            False when a needed refresh could not be applied (caller may retry).
        """
        if not is_skill_prebuilt_tenant(self._agent_id, self._service_id):
            return True
        if self._instance is None:
            logger.debug(
                "[JiuWenSwarmDeepAdapter] refresh_enabled_skills_from_db skipped: instance not ready"
            )
            return False
        # 整段持锁串行（DB 读 → enabled 写 → rail 换装）：同轮 push（持 root
        # 会话锁）、轮边界刷新与会话内 ``_on_installed_skills_changed`` 回调可能
        # 并发到达同一 adapter，换装段 unregister→register→赋值间有 await 挂起点，
        # 交错执行会挂上两个 rail 并让 ``_skill_rail`` 指向陈旧实例。
        async with self._skill_refresh_lock:
            return await self._refresh_enabled_skills_from_db_locked()

    async def _refresh_enabled_skills_from_db_locked(self) -> bool:
        """``refresh_enabled_skills_from_db`` 的持锁执行体（入口已持 ``_skill_refresh_lock``）。"""
        try:
            manager = self._skill_manager or SkillManager(
                workspace_dir=self._workspace_dir,
                service_id=str(self._service_id or ""),
                agent_id=str(self._agent_id or ""),
            )
            names = manager.list_enabled_skill_names()
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "[JiuWenSwarmDeepAdapter] list workspace enabled skills failed: %s",
                exc,
            )
            return False

        self._enabled_skills = [str(name) for name in names if str(name).strip()]

        # 同步刷新预置身份快照（动态授权 trust 判定）；失败保留旧快照。
        try:
            self._refresh_prebuilt_skill_snapshot()
        except Exception:  # noqa: BLE001 — 身份快照刷新失败不阻断技能热刷新
            logger.warning(
                "[JiuWenSwarmDeepAdapter] refresh prebuilt skill identity failed",
                exc_info=True,
            )

        extra_skill_dir: str | None = None
        try:
            from jiuwenswarm.extensions.registry import ExtensionRegistry
            from jiuwenswarm.extensions.hooks_context import SystemPromptHookContext
            from jiuwenswarm.extensions.hook_event import AgentServerHookEvents

            context = SystemPromptHookContext()
            await ExtensionRegistry.get_instance().trigger(
                AgentServerHookEvents.BEFORE_SYSTEM_PROMPT_BUILD, context
            )
            extra_skill_dir = context.skill_dir
        except Exception as exc:  # noqa: BLE001
            logger.debug(
                "[JiuWenSwarmDeepAdapter] refresh_enabled_skills hook skipped: %s",
                exc,
            )

        config = self._config_cache if isinstance(self._config_cache, dict) else {}
        old_rail = self._skill_rail
        new_rail = self._build_skill_rail(
            config,
            include_tools=self._skill_include_tools_for_profile(),
            extra_skill_dir=extra_skill_dir,
        )
        if new_rail is None:
            logger.warning(
                "[JiuWenSwarmDeepAdapter] refresh_enabled_skills_from_db: SkillUseRail rebuild failed"
            )
            return False

        old_unregistered = False
        if old_rail is not None:
            try:
                await self._instance.unregister_rail(old_rail)
                old_unregistered = True
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "[JiuWenSwarmDeepAdapter] unregister old SkillUseRail failed: %s",
                    exc,
                )

        try:
            await self._instance.register_rail(new_rail)
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "[JiuWenSwarmDeepAdapter] register new SkillUseRail failed: %s",
                exc,
            )
            if old_rail is not None and old_unregistered:
                try:
                    await self._instance.register_rail(old_rail)
                except Exception as restore_exc:  # noqa: BLE001
                    logger.warning(
                        "[JiuWenSwarmDeepAdapter] restore old SkillUseRail after refresh failure failed: %s",
                        restore_exc,
                    )
            return False

        self._skill_rail = new_rail
        logger.info(
            "[JiuWenSwarmDeepAdapter] enabled_skills refreshed from DB: count=%s",
            len(self._enabled_skills),
        )
        return True

    async def _unconfigure_active_evolution_rails(self) -> None:
        """Remove cached single-agent evolution rails before rebuilding them."""
        if self._instance is None:
            return

        unregistered_rails: list[Any] = []
        try:
            unconfigure_skill_evolution(self._instance, team=False)
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "[JiuWenSwarmDeepAdapter] evolution bulk unconfigure failed: %s",
                exc,
            )
        unregister = getattr(self._instance, "unregister_rail", None)
        if callable(unregister):
            for attr_name, rail in (
                ("_skill_evolution_rail", self._skill_evolution_rail),
                ("_evolution_interrupt_rail", self._evolution_interrupt_rail),
            ):
                if rail is None:
                    continue
                try:
                    await unregister(rail)
                except Exception as exc:  # noqa: BLE001
                    logger.warning(
                        "[JiuWenSwarmDeepAdapter] evolution rail unregister failed "
                        "attr=%s error=%s",
                        attr_name,
                        exc,
                    )
                    continue
                setattr(self, attr_name, None)
                unregistered_rails.append(rail)
        else:
            self._skill_evolution_rail = None
            self._evolution_interrupt_rail = None
        stale_rails = getattr(self._instance, "_stale_rails", None)
        if isinstance(stale_rails, list):
            removed_ids = {id(rail) for rail in unregistered_rails}
            self._instance._stale_rails = [  # pylint: disable=protected-access
                rail for rail in stale_rails if id(rail) not in removed_ids
            ]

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
        if not get_evolution_enabled(self._config_cache):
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
        Config: ``react.evolution.skill_evolution`` enables the rail; legacy
        ``evolution.skill_create`` remains supported for backward compatibility.
        """
        try:
            skill_create_enabled = (
                get_skill_evolution_enabled(config)
                or get_skill_create_enabled(config)
            )
            if not skill_create_enabled:
                logger.debug("[JiuWenSwarmDeepAdapter] SkillCreateRail disabled by config")
                return None

            from openjiuwen.extensions.observability.demand import (
                get_trajectory_span_processor,
            )

            language = config.get("language", "cn")
            skills_dirs = self._resolve_skill_dirs()
            rail = SkillCreateRail(
                skills_dir=skills_dirs[0] if skills_dirs else str(get_agent_skills_dir()),
                auto_trigger=True,
                language=language,
                trajectory_span_processor=get_trajectory_span_processor(),
            )
            self._skill_create_rail = rail
            logger.info("[JiuWenSwarmDeepAdapter] SkillCreateRail created with auto_trigger=True")
        except Exception as exc:
            logger.warning("[JiuWenSwarmDeepAdapter] SkillCreateRail create failed: %s", exc)
            rail = None
        return rail


    @staticmethod
    def _build_tool_result_normalize_rail() -> Any | None:
        """Build ToolResultNormalizeRail（T1 出口归一，priority=82）.

        开关在 rail 内部经 config 懒加载（tool_result_normalize_enabled /
        tool_result_llm_render_enabled），rail 构建本身不读 config。
        """
        try:
            from jiuwenswarm.agents.harness.common.rails.tool_result_normalize_rail import (
                ToolResultNormalizeRail,
            )

            rail = ToolResultNormalizeRail()
            logger.info("[JiuWenSwarmDeepAdapter] ToolResultNormalizeRail create success")
            return rail
        except Exception as exc:
            logger.warning(
                "[JiuWenSwarmDeepAdapter] ToolResultNormalizeRail create failed: %s", exc
            )
            return None

    def _build_deepresearch_execution_rail(
        self,
    ) -> DeepResearchExecutionRail | None:
        """Build the native HITL bridge for deepresearch_execute."""
        try:
            rail = DeepResearchExecutionRail(
                model_provider=lambda: self._model,
                materials_context_provider=self._get_deepresearch_material_context,
                mcp_context_provider=self._get_deepresearch_mcp_context,
                request_route_provider=self._get_deepresearch_tool_context,
            )
            logger.info(
                "[JiuWenSwarmDeepAdapter] DeepResearchExecutionRail create success"
            )
            return rail
        except Exception as exc:
            logger.warning(
                "[JiuWenSwarmDeepAdapter] DeepResearchExecutionRail create failed: %s",
                exc,
            )
            return None


    def _build_task_planning_rail(
        self, config: dict[str, Any] | None = None
    ) -> TaskPlanningRail | None:
        """Build TaskPlanningRail from ``react.task_planning`` config.

        ``config`` should be the react section (same shape as ``_config_cache``).
        """
        try:
            from openjiuwen.harness.rails.task_planning_rail import (
                resolve_task_planning_rail_kwargs,
            )

            react_cfg = config if config is not None else self._config_cache
            rail_kwargs = resolve_task_planning_rail_kwargs(react_cfg)
            task_planning_rail = ConcurrentSafeTaskPlanningRail(**rail_kwargs)
            logger.info(
                "[JiuWenSwarmDeepAdapter] TaskPlanningRail create success "
                "enable_progress_repeat=%s list_tool_call_interval=%s",
                task_planning_rail.enable_progress_repeat,
                task_planning_rail.list_tool_call_interval,
            )
        except Exception as exc:
            logger.warning("[JiuWenSwarmDeepAdapter] TaskPlanningRail create failed: %s", exc)
            task_planning_rail = None
        return task_planning_rail

    def _build_subagent_rail(
        self,
        config_base: dict[str, Any] | None = None,
    ) -> SubagentRail | None:
        """Build SubagentRail for subagent delegation.

        The adapter supplies this rail so ``create_deep_agent()`` skips its
        own default SubagentRail. That is the only place
        ``react.subagent_runtime.enabled`` can reach the rail.
        """
        from jiuwenswarm.agents.harness.common.rails.browser_task_prompt_rail import (
            BrowserTaskPromptRail,
        )

        enable_runtime = self._resolve_enable_subagent_runtime(config_base)
        try:
            from jiuwenswarm.agents.harness.common.tools.subagent_compat import (
                install_subagent_control_compat_patch,
            )

            install_subagent_control_compat_patch(
                mirror_child_stream=is_subagent_mirror_child_stream_enabled(config_base),
            )
        except Exception as exc:
            logger.warning(
                "[JiuWenSwarmDeepAdapter] subagent control compat skipped: %s",
                exc,
            )
            enable_runtime = False
        try:
            subagent_rail = BrowserTaskPromptRail(
                enable_subagent_runtime=enable_runtime,
            )
            logger.info(
                "[JiuWenSwarmDeepAdapter] SubagentRail create success "
                "(load-aware browser policy, subagent_runtime=%s)",
                enable_runtime,
            )
        except Exception as exc:
            logger.warning("[JiuWenSwarmDeepAdapter] SubagentRail create failed: %s", exc)
            subagent_rail = None
        return subagent_rail

    def _build_structured_ask_user_rail(self) -> StructuredAskUserRail | None:
        """Build StructuredAskUserRail for agent mode clarification.

        deep / flash 传入模板表：模型可用 ask_user(template_id="revise") 引用
        再改改两轮卡，题目由引擎展开，System Prompt 不必携带题目全文。
        code 适配器有自己的构建方法，不传模板表。
        """
        try:
            return StructuredAskUserRail(
                language=self._resolve_runtime_language(),
                templates=ASK_USER_TEMPLATES,
            )
        except Exception as exc:
            logger.warning("[JiuWenSwarmDeepAdapter] StructuredAskUserRail create failed: %s", exc)
            return None


    # 重索引延时（秒）：embedding 配置变更后，延后这段时间再跑一次全量重索引。
    # 配合 _schedule_memory_reindex 的 debounce，连续改多次只在最后一次后跑一次。
    _MEMORY_REINDEX_DELAY_SECONDS: float = 5.0
    _MEMORY_REINDEX_KEYS: set[tuple[str, str]] = set()
    _MEMORY_REINDEX_KEYS_LOCK = threading.Lock()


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

    def _build_agent_workspace(self, *, language: str | None = None) -> Workspace:
        from jiuwenswarm.common.path_provider import PathCategory
        from jiuwenswarm.common.utils import (
            _dispatch_path,
            _dispatch_workspace_directories,
        )

        root = self._workspace_dir or "./"
        overridden = _dispatch_path(
            PathCategory.WORKSPACE, explicit=self._workspace_dir,
        )
        if overridden is not None:
            root = str(overridden)
        workspace = Workspace(
            root_path=root, language=language or self._resolve_runtime_language(),
        )
        for node in _dispatch_workspace_directories() or []:
            workspace.set_directory(node)
        return workspace

    def _get_memory_workspace(self):
        """构造记忆用的 Workspace 对象（与 _make_deep_agent_config 中构造方式一致）。"""
        resolved_language = getattr(self, "_resolved_language", None) or "zh"
        return self._build_agent_workspace(language=resolved_language)

    def _build_memory_rail(self, mode: str) -> MemoryRail | None:
        try:
            config = (
                self._startup_config_base
                if isinstance(self._startup_config_base, dict)
                else get_config()
            )
            embed_config = get_embed_config()
            has_api_key = embed_config.get("api_key") if isinstance(embed_config, dict) else None
            has_base_url = embed_config.get("base_url") if isinstance(embed_config, dict) else None
            has_model = embed_config.get("model") if isinstance(embed_config, dict) else None
            if not all([has_api_key, has_base_url, has_model]):
                embed_cfg = config.get("embed") if isinstance(config, dict) else None
                embed_cfg = embed_cfg if isinstance(embed_cfg, dict) else {}
                embed_config = {
                    "api_key": embed_cfg.get("embed_api_key"),
                    "base_url": embed_cfg.get("embed_base_url") or embed_cfg.get("embed_api_base"),
                    "model": embed_cfg.get("embed_model"),
                }
                has_api_key = embed_config.get("api_key")
                has_base_url = embed_config.get("base_url")
                has_model = embed_config.get("model")
            if not all([has_api_key, has_base_url, has_model]):
                logger.warning(
                    "[JiuWenSwarmDeepAdapter] MemoryRail create failed: No available embedding config"
                )
            self._is_proactive_memory = is_proactive_memory(mode, config)
            memory_rail = MemoryRail(
                embedding_config=EmbeddingConfig(
                    model_name=embed_config.get("model"),
                    base_url=embed_config.get("base_url"),
                    api_key=embed_config.get("api_key"),
                ),
                is_proactive=self._is_proactive_memory,
            )
            logger.info("[JiuWenSwarmDeepAdapter] MemoryRail create success")
        except Exception as exc:
            logger.warning("[JiuWenSwarmDeepAdapter] MemoryRail create failed: %s", exc)
            memory_rail = None
        return memory_rail


    def _build_circuit_breaker_rail(self) -> CircuitBreakerRail | None:
        """Build develop's loop-detection rail. Default off; dest-stable RAS stays on.

        The non_retryable_tool detector is only mounted when
        ``execution_guard.circuit_breaker.enabled`` is true. Default deployments
        keep agent_ras as the loop-detection chain, which does not consume
        ``tool_result_contract``.
        """
        try:
            guard_cfg = (get_config() or {}).get("execution_guard") or {}
            cb_cfg = guard_cfg.get("circuit_breaker") if isinstance(guard_cfg, dict) else {}
            if not isinstance(cb_cfg, dict):
                cb_cfg = {}
            if cb_cfg.get("enabled", False) is not True:
                logger.info(
                    "[JiuWenSwarmDeepAdapter] CircuitBreakerRail disabled by config; "
                    "agent_ras is the active loop-detection chain and does not consume "
                    "tool_result_contract (non_retryable_tool inactive)"
                )
                return None
            defaults = CircuitBreakerConfig()
            config = _circuit_breaker_config_from_mapping(cb_cfg, defaults)
            if config is None:
                logger.warning(
                    "[JiuWenSwarmDeepAdapter] CircuitBreakerRail invalid thresholds"
                )
                return None
            rail = CircuitBreakerRail(config, language=self._resolve_runtime_language())
            logger.info("[JiuWenSwarmDeepAdapter] CircuitBreakerRail create success")
            return rail
        except Exception as exc:
            logger.warning("[JiuWenSwarmDeepAdapter] CircuitBreakerRail create failed: %s", exc)
            return None

    def _build_stalled_access_circuit_rail(self) -> Any | None:
        """Stop strategy-level auth/credential retry loops."""
        if _env_truthy("JIUWEN_DISABLE_STALLED_ACCESS_RAIL"):
            logger.info(
                "[JiuWenSwarmDeepAdapter] StalledAccessCircuitRail disabled by env"
            )
            return None
        try:
            from jiuwenswarm.agents.harness.common.rails.execution_guard.stalled_access_circuit_rail import (
                StalledAccessCircuitRail,
            )

            guard_cfg = (get_config() or {}).get("execution_guard") or {}
            stalled_cfg = guard_cfg.get("stalled_access") if isinstance(guard_cfg, dict) else {}
            if not isinstance(stalled_cfg, dict):
                stalled_cfg = {}
            if stalled_cfg.get("enabled", True) is False:
                logger.info(
                    "[JiuWenSwarmDeepAdapter] StalledAccessCircuitRail disabled by config"
                )
                return None
            try:
                auth_threshold = int(stalled_cfg.get("auth_threshold", 5))
                probe_threshold = int(stalled_cfg.get("probe_threshold", 3))
                window_seconds = float(stalled_cfg.get("window_seconds", 1800))
            except (TypeError, ValueError):
                logger.warning(
                    "[JiuWenSwarmDeepAdapter] StalledAccessCircuitRail invalid thresholds; "
                    "using defaults"
                )
                auth_threshold, probe_threshold, window_seconds = 5, 3, 1800.0

            rail = StalledAccessCircuitRail(
                auth_threshold=auth_threshold,
                probe_threshold=probe_threshold,
                window_seconds=window_seconds,
                language=self._resolve_runtime_language(),
            )
            logger.info(
                "[JiuWenSwarmDeepAdapter] StalledAccessCircuitRail create success"
            )
            return rail
        except Exception as exc:
            logger.warning(
                "[JiuWenSwarmDeepAdapter] StalledAccessCircuitRail create failed: %s",
                exc,
            )
            return None

    def _build_last_iteration_finalize_rail(self) -> Any | None:
        """Return a partial result when the ReAct budget is exhausted."""
        if _env_truthy("JIUWEN_DISABLE_LAST_ITERATION_FINALIZE_RAIL"):
            logger.info(
                "[JiuWenSwarmDeepAdapter] LastIterationFinalizeRail disabled by env"
            )
            return None
        try:
            from jiuwenswarm.agents.harness.common.rails.last_iteration_finalize_rail import (
                LastIterationFinalizeRail,
            )

            rail = LastIterationFinalizeRail(language=self._resolve_runtime_language())
            logger.info(
                "[JiuWenSwarmDeepAdapter] LastIterationFinalizeRail create success"
            )
            return rail
        except Exception as exc:
            logger.warning(
                "[JiuWenSwarmDeepAdapter] LastIterationFinalizeRail create failed: %s",
                exc,
            )
            return None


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
                agent_id=self._agent_id,
                service_id=self._service_id,
                skill_dirs_provider=lambda: (
                    self._skill_rail.skills_dir if self._skill_rail is not None else []
                ),
            )
            logger.info("[JiuWenSwarmDeepAdapter] RuntimePromptRail create success")
        except Exception as exc:
            logger.warning("[JiuWenSwarmDeepAdapter] RuntimePromptRail create failed: %s", exc)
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

    def _build_a2a_outbound_toolkit_rail(self) -> A2AOutboundToolkitRail | None:
        return A2AOutboundToolkitRail(
            runtime_route=self._get_a2a_outbound_tool_route,
            runtime_resource_id=self._get_a2a_outbound_tool_resource_id,
        )

    def _get_a2a_outbound_tool_resource_id(self) -> str:
        """Resolve resource identity from the same source as the A2A route."""
        if str(get_runtime_tool_session_id() or "").strip():
            return str(get_runtime_tool_resource_id() or "").strip()
        route = self._current_request_route
        if str(route.get("session_id") or "").strip():
            return str(route.get("resource_id") or "").strip()
        from jiuwenswarm.common.request_identity import web_routing_identity

        return str(
            web_routing_identity(self._runtime_cron_tool_context.metadata).get("bot_id") or ""
        ).strip()

    def _get_a2a_outbound_tool_route(self) -> tuple[str, str]:
        """Return an adapter-owned route that survives DeepAgent task boundaries."""
        context_session = str(get_runtime_tool_session_id() or "").strip()
        if context_session:
            context_channel = str(get_runtime_tool_channel_id() or "").strip()
            return context_session, context_channel or "default"

        route = self._current_request_route
        session_id = str(route.get("session_id") or "").strip()
        channel_id = str(route.get("channel_id") or "").strip()
        if session_id:
            return session_id, channel_id or "default"

        runtime_context = self._runtime_cron_tool_context
        session_id = str(runtime_context.session_id or "").strip()
        channel_id = str(runtime_context.channel_id or "").strip()
        return session_id, channel_id or "default"

    def _build_progressive_tool_rail(
        self, config: dict[str, Any]
    ) -> ProgressiveToolRail | None:
        """Build progressive tool rail from react.tool_lazy_load config."""
        rail = build_progressive_tool_rail_from_config(
            config,
            language=self._resolve_runtime_language(),
            agent_id=self._tool_owner_id(),
            agent_card_id=self._tool_owner_id(),
            deepresearch_context_provider=self._get_deepresearch_tool_context,
            active_skill_provider=self._get_progressive_active_skill,
        )
        if rail is not None:
            # CR-13：装配/热更同步先于卡片注册（缓存空窗），declared 过滤彼时
            # 无从判定；缓存填充后由 rail 回调补一次 ContextAssemble 同步，
            # 避免未过滤名单长期驻留。
            rail.add_prompt_allowlist_listener(
                self._sync_context_assemble_allowlist_from_progressive
            )
            logger.info(
                "[JiuWenSwarmDeepAdapter] ProgressiveToolRail mounted mode=%s",
                "progressive" if rail.enabled else "skill-gate-only",
            )
        return rail

    def _sync_context_assemble_allowlist_from_progressive(self) -> None:
        """Re-sync ContextAssemble allowlist once the progressive cache fills (CR-13).

        Invoked by ProgressiveToolRail when ``prompt_tool_allowlist()`` changes
        after a deferred-cache refresh. Reads the CURRENT rail instances so a
        mid-session rebuild stays correct.
        """
        _sync_context_assemble_tool_allowlist(
            getattr(self, "_context_assemble_rail", None),
            getattr(self, "_progressive_tool_rail", None),
        )

    def _get_progressive_active_skill(self) -> str | None:
        """Return active-skill state for this adapter's current session."""
        session_id = str(self._skill_rail_session_id() or "").strip()
        if not session_id:
            session_id = str(get_runtime_tool_session_id() or "").strip()
        if not session_id:
            session_id = str(
                self._current_request_route.get("session_id") or ""
            ).strip()
        if not session_id:
            session_id = str(
                self._runtime_cron_tool_context.session_id or ""
            ).strip()
        return get_session_active_skill(session_id) if session_id else None


    async def _get_deepresearch_mcp_context(self) -> list[dict[str, Any]]:
        from jiuwenswarm.agents.harness.common.tools.deepresearch.mcp_search import get_search_mcp_context

        def request_state():
            return (getattr(self, "_deepresearch_mcp_snapshot", None),
                    self._active_office_claw_mcp, self._current_request_route)

        def resolve_permission_config(**kwargs):
            return self._resolve_permission_config_for_agent(**kwargs)

        return await get_search_mcp_context(
            self, registry_provider=get_mcp_server_registry,
            owner_policy_provider=get_effective_permissions_config,
            request_state=request_state,
            resolve_permission_config=resolve_permission_config,
        )

    async def _get_deepresearch_material_context(self) -> dict[str, Any] | None:
        # Per-session adapter snapshot survives long-lived runner Task boundaries.
        context = copy.deepcopy(self._current_request_route.get("materials_context"))
        if context is None:
            return None
        if not context["files"]:
            return context
        try:
            permission_config = self._resolve_permission_config_for_agent(
                session_id=str(self._current_request_route.get("session_id") or "")
            )
        except Exception:
            # Unknown policy must not authorize material reads or expose config data.
            logger.warning("[DeepResearch] Material permission configuration unavailable")
            permission_config = {}
        enabled = permission_config.get("enabled") if isinstance(permission_config, dict) else None
        key = getattr(getattr(self, "_permission_rail", None), "permission_key", None)
        from jiuwenswarm.agents.harness.common.rails.permissions.permission_runtime import (
            PermissionLevel,
            check_permission_by_key,
        )

        for item in context["files"]:
            if enabled is False:
                # A disabled permission system intentionally has no PermissionRail.
                item["read_allowed"] = True
            elif enabled is not True or not key:
                item["read_allowed"] = False
            else:
                try:
                    result = await check_permission_by_key(
                        "read_file", {"file_path": item.get("path", "")}, key
                    )
                except Exception:
                    # 路由身份重建会注销旧 key，并发中的材料求值可能查到已注销
                    # 的 key；按拒绝处理，避免打断整个 deepresearch 流程。
                    logger.warning(
                        "[DeepResearch] Material read permission check failed",
                        exc_info=True,
                    )
                    item["read_allowed"] = False
                else:
                    # 未登记 key → None，按拒绝（与原先异常路径一致）。
                    item["read_allowed"] = (
                        result is not None
                        and result.permission == PermissionLevel.ALLOW
                    )
        return context

    def _get_deepresearch_tool_context(self) -> dict[str, Any]:
        """Return the adapter-owned route that survives runner task boundaries.

        Prefers the per-session-adapter ``_current_request_route`` snapshot
        (captured from request.* at chat request entry) so deepresearch_stream
        progress pushes bind to the originating session/request even when
        concurrent requests leak module-level ``_CRON_TOOL_*`` bindings into
        background tool tasks. Falls back to ``_runtime_cron_tool_context``
        for cron-triggered paths that don't populate the snapshot.
        """
        route = self._current_request_route
        if route.get("session_id"):
            scope = RuntimeScopeKey.from_adapter(
                self, session_id=route["session_id"]
            )
            output_dir = str(route.get("output_dir") or "").strip()
            return {
                "request_id": str(route.get("request_id") or ""),
                "channel_id": str(route.get("channel_id") or ""),
                "session_id": scope.session_id,
                "service_id": scope.service_id,
                "agent_id": scope.agent_id,
                "deepresearch_followup": route.get("deepresearch_followup"),
                "workspace_key": scope.workspace_key,
                "todo_tool_provider": lambda: self._get_todo_modify_tool(scope.session_id),
                "todo_owner_required": self._deepresearch_requires_todo_owner,
                "output_dir": self._deepresearch_artifact_output_dir(
                    route.get("output_dir")
                ),
            }
        context = self._runtime_cron_tool_context
        metadata = context.metadata if isinstance(context.metadata, dict) else {}
        scope = RuntimeScopeKey.from_adapter(self, session_id=context.session_id)
        request_workspace = metadata.get("workspace_dir") or metadata.get("project_dir")
        return {
            "request_id": str(metadata.get("request_id") or ""),
            "channel_id": str(context.channel_id or ""),
            "session_id": scope.session_id,
            "service_id": scope.service_id,
            "agent_id": scope.agent_id,
            "workspace_key": scope.workspace_key,
            "todo_tool_provider": lambda: self._get_todo_modify_tool(scope.session_id),
            "todo_owner_required": self._deepresearch_requires_todo_owner,
            "output_dir": self._deepresearch_artifact_output_dir(
                metadata.get("project_dir")
            ),
        }

    def _deepresearch_artifact_output_dir(
        self, request_workspace: str | None = None
    ) -> str:
        """Return the current session workspace, or the legacy artifact root."""
        normalized_request_workspace = (
            request_workspace.strip()
            if isinstance(request_workspace, str)
            else ""
        )
        session_workspace = normalized_request_workspace or str(
            getattr(self, "_project_dir", None) or ""
        ).strip()
        if session_workspace:
            return _resolve_artifact_dir(session_workspace)
        workspace = _resolve_artifact_dir(
            str(getattr(self, "_workspace_dir", None) or get_agent_workspace_dir())
        )
        return str(Path(workspace) / "projects")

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
            sync_evolution_disabled_skills(self._skill_evolution_rail, new_disabled)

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

    def _instantiate_rails(
        self,
        rail_infos: list["_RailBuildInfo"],
        config_base: dict[str, Any],
    ) -> list[Any]:
        """Build each declared rail in order, then attach the two standing ones.

        Shared by the agent and code rail sets, which differ only in what they
        declare. Rail construction is the bulk of ``create_instance``, so each
        one is timed separately and the breakdown is logged slowest-first once
        the total crosses :data:`_SLOW_RAIL_BUILD_MS` — an aggregate over a
        dozen-plus rails says nothing about which to look at.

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
        for info in rail_infos:
            rail_instance = info.build_func(**info.params)
            stage_timer.mark(info.attr_name.lstrip("_"))
            if rail_instance is not None:
                setattr(self, info.attr_name, rail_instance)
                rails_list.append(rail_instance)
            else:
                logger.warning("%s Rail %s build returned None", log_prefix, info.attr_name)

        # 从环境变量加载额外 Rails（非侵入式扩展；仅企业版）
        extra_rails = _load_extra_rails_from_env()
        if extra_rails:
            rails_list.extend(extra_rails)
            logger.info(
                "%s Extra rails loaded from env: %s",
                log_prefix,
                [type(r).__name__ for r in extra_rails],
            )
        stage_timer.mark("extra_rails")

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
        # self-disables (before_* returns early when there is no run root span), so
        # attaching it unconditionally is safe and also adapts to runtime
        # enable/disable of agent_observability without rebuilding the agent.
        # The harness rail owns the complete single-agent tier; team identity is
        # supplied separately by the team blueprint.
        try:
            from openjiuwen.harness.observability import AgentObservabilityRail

            rails_list.append(AgentObservabilityRail())
        except Exception as exc:
            logger.warning("%s Failed to attach AgentObservabilityRail: %s", log_prefix, exc)
        stage_timer.mark("observability_rail")

        # Bind tenant checkpointer after rails exist (set_checkpoint runs earlier).
        self._bind_checkpointer_to_rails()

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

        与 code 侧的区别只在构造参数：work 不引用 explore_agent / plan_agent，
        白名单只放调研与计划文件写入，其余会产生业务副作用的工具在 plan 期间
        一律被拦截。
        """
        try:
            from jiuwenswarm.agents.harness.work.rails.work_agent_mode_rail import (
                WorkAgentModeRail,
            )

            return WorkAgentModeRail(language=self._resolve_runtime_language())
        except Exception as exc:
            logger.warning("[JiuWenSwarmDeepAdapter] WorkAgentModeRail create failed: %s", exc)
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
            _RailBuildInfo("_request_summary_rail", self._build_request_summary_rail),
            _RailBuildInfo("_model_routing_rail", self._build_model_routing, {"config": config_base}),
            _RailBuildInfo("_runtime_prompt_rail", self._build_runtime_prompt_rail),
            _RailBuildInfo("_response_prompt_rail", self._build_response_prompt_rail),
            _RailBuildInfo(
                "_multimodal_image_rail",
                _build_multimodal_image_rail,
                {
                    # 请求时回退到 deep_config.enable_read_image_multimodal（由模型能力解析写入）。
                    "enable_image_multimodal": None,
                    "max_total_bytes": config.get("multimodal_image_budget"),
                    "max_visual_tokens": config.get("multimodal_image_token_budget"),
                    "max_count": config.get("multimodal_image_max_count"),
                },
            ),
            _RailBuildInfo(
                "_deepresearch_execution_rail",
                self._build_deepresearch_execution_rail,
            ),
            # ProgressiveToolRail 与 StreamEventRail 同 priority=80：注册序须在
            # _stream_event_rail 之前（rail 按 priority 降序 + 同值保序执行），
            # 其 before_model_call 先把过滤后的可见工具集写回 ctx.inputs.tools，
            # _ensure_tool_call_goal_prompt 才能依据过滤后可见集门控团队条款；
            # 注册序在后时门控读到过滤前全量集，团队场景注入幽灵工具引导
            # （spawn_teammate / send_message / build_team 等已被过滤的工具）。
            # 契约由 _validate_call_goal_rail_contract 在装配期显式校验，错序即报错。
            _RailBuildInfo(
                "_progressive_tool_rail",
                self._build_progressive_tool_rail,
                {"config": config},
            ),
            _RailBuildInfo("_stream_event_rail", self._build_stream_event_rail),
            _RailBuildInfo(
                "_tool_result_normalize_rail",
                self._build_tool_result_normalize_rail,
            ),
            # opt-in: AGENT_EXTENSION_CONFIG_DEBUG_RAIL=1 (default off)
            _RailBuildInfo(
                "_extension_config_debug_rail",
                _build_extension_config_debug_rail,
            ),
            _RailBuildInfo(
                "_task_planning_rail",
                self._build_task_planning_rail,
                {"config": config},
            ),
            _RailBuildInfo("_security_rail", self._build_security_rail),
            _RailBuildInfo("_heartbeat_rail", _build_heartbeat_rail),
            _RailBuildInfo("_context_overflow_recovery_rail", self._build_context_overflow_recovery_rail),
            _RailBuildInfo(
                "_llm_retry_rail",
                _build_llm_retry_rail,
                {"config_base": config_base},
            ),
            _RailBuildInfo("_circuit_breaker_rail", self._build_circuit_breaker_rail),
            _RailBuildInfo("_avatar_rail", _build_avatar_rail),
            _RailBuildInfo(
                "_subagent_rail",
                self._build_subagent_rail,
                {"config_base": config_base},
            ),
            _RailBuildInfo(
                "_permission_rail",
                self._build_permission_rail_for_agent,
                {
                    "config": config_base,
                    "llm": self._model,
                    "model_name": config_base.get("models", {})
                    .get("default", {})
                    .get("model_client_config", {})
                    .get("model_name", "gpt-4"),
                },
            ),
            # 须在 _permission_rail 之后构建：engine 复用权限 Rail 实例的引擎。
            _RailBuildInfo("_skill_authorization_rail", self._build_skill_authorization_rail),
            _RailBuildInfo(
                "_context_processor_rail",
                _build_context_processor_rail,
                {"config": self._config_cache},
            ),
            # 与上游 02957a531 对齐：挂到 context_processor_rail 之后，
            # 保证 ON_USER_MESSAGE 投影替换发生在上下文初始化链路之后。
            _RailBuildInfo(
                "_eternal_conversation_rail", self._build_eternal_conversation_rail
            ),
        ]

        if not mode.startswith("team") and not mode.startswith("code"):
            rail_infos.append(
                _RailBuildInfo(
                    "_stalled_access_circuit_rail",
                    self._build_stalled_access_circuit_rail,
                )
            )
            rail_infos.append(
                _RailBuildInfo(
                    "_last_iteration_finalize_rail",
                    self._build_last_iteration_finalize_rail,
                )
            )

        # SkillEvolutionRail / TTSERail 不在冷启动时挂载，由 _update_rails_for_mode
        # 经 _reconcile_evolution_rails 按配置按需注册/注销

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
        if mode not in {"team", "team.plan", "code.team"}:
            rail_infos.insert(
                4 if self._filesystem_rail_enabled_for_profile() else 3,
                _RailBuildInfo(
                    "_a2a_outbound_toolkit_rail",
                    self._build_a2a_outbound_toolkit_rail,
                ),
            )
        rail_infos.insert(
            5 if self._filesystem_rail_enabled_for_profile() else 4,
            _RailBuildInfo(
                "_symphony_orchestration_rail",
                self._build_symphony_orchestration_rail,
            ),
        )
        if isinstance(mode, str) and mode.startswith("agent"):
            rail_infos.append(_RailBuildInfo("_ask_user_rail", self._build_structured_ask_user_rail))
        # TaskExecutionRail 仅在冷启动时创建/注册，不参与热重载重建。
        # 切换 enable_task_execution_rail 需重启实例生效（by design）。
        if self._task_execution_rail_enabled():
            rail_infos.append(
                _RailBuildInfo("_task_execution_rail", _build_task_execution_rail)
            )
        else:
            self._task_execution_rail = None

        # SkillTurboPromptRail: 注入 skill_acceleration_exec 使用指南
        # 仅在 skill_turbo.enabled = true 时生效
        rail_infos.append(
            _RailBuildInfo(
                "_skill_turbo_prompt_rail",
                self._build_skill_turbo_prompt_rail,
            )
        )
        # SkillTurboDeliverySummaryRail: 外层 tool_result 之后发出 PPT 交付总结
        rail_infos.append(
            _RailBuildInfo(
                "_skill_turbo_delivery_summary_rail",
                self._build_skill_turbo_delivery_summary_rail,
            )
        )

        # SkillProtocolPromptRail: 注入技能执行规范（skill_protocol 段），仅 agent 模式挂载。
        if isinstance(mode, str) and mode.startswith("agent"):
            rail_infos.append(
                _RailBuildInfo(
                    "_skill_protocol_prompt_rail",
                    _build_skill_protocol_prompt_rail,
                )
            )
        else:
            self._skill_protocol_prompt_rail = None

        # RemoteSkillReadOnlyPromptRail: 提示声明为只读的沙箱技能目录（F_07）。
        # 全部模式挂载（flash 适配器不走本装配链）；没有只读的沙箱技能时 rail 空转（零影响）。
        rail_infos.append(
            _RailBuildInfo(
                "_remote_skill_read_only_prompt_rail",
                _build_remote_skill_read_only_prompt_rail,
            )
        )

        rail_infos.insert(
            0,
            _RailBuildInfo(
                "_skill_credential_injection_rail",
                self._build_skill_credential_injection_rail,
                {"config": config},
            ),
        )
        rail_infos.insert(
            1,
            _RailBuildInfo(
                "_skill_active_state_rail",
                self._build_skill_active_state_rail,
                {"config": config},
            ),
        )
        # SkillSleepRail is always mounted;
        # per-skill selfEvolution decides whether a sleep cycle actually runs.
        rail_infos.insert(
            2,
            _RailBuildInfo(
                "_skill_sleep_rail",
                self._build_skill_sleep_rail,
                {"config": config},
            ),
        )

        # 统一工具开关（黑名单）：在其它工具注册后注销被禁用的工具。
        # priority=1 确保最后执行，此时工具已全部注册。
        rail_infos.append(
            _RailBuildInfo(
                "_disabled_tools_rail",
                self._build_disabled_tools_rail,
                {"config": config},
            )
        )

        # work 单 agent 常挂 plan rails，与 code 侧一致：plan 是会话运行期状态，
        # 不是另一种 agent 装配，所以不能按 sub_mode 决定挂不挂——否则开关 Plan
        # 就得换 agent 实例，内存里的对话上下文会跟着一起丢。
        #
        # 非 plan 态它们几乎不做事：``AgentModeRail.before_model_call`` 会把
        # enter/exit_plan_mode 从模型可见工具里滤掉（``WorkAgentModeRail`` 再补上
        # switch_mode），审批 rail 只拦 ``exit_plan_mode``，普通模式下不会触发。
        #
        # team 装配跳过：team 会话 plan_mode 恒 normal、无 plan 入口，挂载只带来
        # 每轮 load_state 与工具过滤开销（评审 CR-5，2026-09-29）。两属性无
        # 读取点，team 适配器不设它们。
        if mode not in {"team", "team.plan", "code.team"}:
            rail_infos.append(
                _RailBuildInfo("_work_agent_mode_rail", self._build_work_agent_mode_rail)
            )
            rail_infos.append(
                _RailBuildInfo("_work_plan_approval_rail", _build_work_plan_approval_rail)
            )

        # 回合级终态帧（S3 契约 §5.2，改造点 J2）：deep 默认挂，与 todo 级事件
        # 双层并存。team 装配跳过：专家团的任务段由 team.task 事件驱动，不在
        # 本契约范围。flash 经白名单保留本项，构建走其覆写的 _build_turn_finalizer_rail。
        if mode not in {"team", "team.plan", "code.team"}:
            rail_infos.append(
                _RailBuildInfo("_turn_finalizer_rail", self._build_turn_finalizer_rail)
            )

        rails = self._instantiate_rails(rail_infos, config_base)
        # 隐式契约显式校验（见 _validate_call_goal_rail_contract）：progressive /
        # stream 同 priority=80 保序，注册序或 priority 被改动会让 call_goal
        # 门控读到过滤前工具集（团队幽灵引导）——装配期 fail fast，不静默。
        # 校验挂本方法而非共用的 _instantiate_rails：code 适配器重写
        # _build_agent_rails 自建 rail_infos（_stream_event_rail 固定前段、
        # _progressive_tool_rail 仅 normal/plan 末尾追加），注册序与本契约相反，
        # 但 code 工具面无团队工具、门控不受该序影响，不得被误伤；flash 经
        # _instantiate_rails 覆写装配后仍回到本方法，契约保护不丢。
        _validate_call_goal_rail_contract(rails)
        return rails

    def _build_turn_finalizer_rail(self) -> TurnFinalizerRail:
        """回合收尾 rail（S3 契约 §5.2，改造点 J2）——deep / code 共用装配。

        待办读盘与落盘都走已挂载的 todo 工具实例（磁盘权威）。loader 在 invoke
        收尾时才解析 todo rail，不依赖装配顺序；deep / code 新问题会切换代际，
        旧代条目留在 todo.json，这里按当前代际 token 过滤。completer 直接调修改
        工具的 invoke：deep 的执行契约完成检查在工具内，拒绝即抛错，由 rail 改记
        unconfirmed。todo 工具缺席（rail 未挂载 / 未初始化）时 loader 返回 None，
        rail 不发终态帧。flash 覆写本方法，改走 FlashTodoRail 的 todo 引擎。
        """
        async def _load_todo_rows(ctx: Any) -> list[Any] | None:
            tool = self._turn_todo_tool()
            session = getattr(ctx, "session", None)
            if tool is None or session is None:
                return None
            try:
                rows = await tool.load_todos(session.get_session_id())
            except Exception as exc:  # noqa: BLE001
                if "not found" not in str(exc).lower():
                    raise
                # todo.json 尚未创建：本回合无待办（契约 §5.1-5「按无待办处理」）。
                return []
            return filter_todos_for_execution(rows, get_todo_generation_token(session))

        async def _complete_todo_rows(ctx: Any, todo_ids: list[str]) -> Any:
            # 收尾核对判 completed 的项经修改工具落盘（磁盘权威）。
            tool = self._turn_todo_tool(action="modify")
            session = getattr(ctx, "session", None)
            if tool is None or session is None:
                raise RuntimeError("todo modify tool unavailable")
            return await tool.invoke(
                {"action": "update", "todos": [{"id": todo_id, "status": "completed"} for todo_id in todo_ids]},
                session=session,
            )

        return TurnFinalizerRail(
            todo_loader=TurnTodoLoader(load=_load_todo_rows),
            todo_completer=TurnTodoCompleter(complete=_complete_todo_rows),
        )

    def _turn_todo_tool(self, action: str | None = None) -> Any:
        """当前挂载的 todo 工具实例：code 的 _code_task_planning_rail 或 deep 的
        _task_planning_rail；``action="modify"`` 取修改工具，否则取首个 todo 工具。"""
        todo_rail = (
            getattr(self, "_code_task_planning_rail", None)
            or getattr(self, "_task_planning_rail", None)
        )
        tools = getattr(todo_rail, "tools", None) or []
        if action is None:
            for tool in tools:
                if callable(getattr(tool, "load_todos", None)):
                    return tool
            return None
        for tool in tools:
            if getattr(tool, "_todo_action", None) == action:
                return tool
        return None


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
        workspace_obj = self._build_agent_workspace(language=resolved_language)
        normalized_tool_cards = [
            tool.card if hasattr(tool, "card") else tool for tool in (tool_cards or [])
        ]
        configured_subagents, should_add_general_agent = self._build_configured_subagents(model, config, config_base)
        # Hot reload uses configure(); factory inject does not run again.
        # Disabled tools are enforced by DisabledToolsRail on parent + inherited
        # onto general-purpose (stock agent-core copies non-SubagentRail rails);
        # do not pass disabled_tools= here — older openjiuwen factory rejects it.
        from jiuwenswarm.agents.harness.common.tools.subagent_executor.excluded_spawn_tools import (
            filter_excluded_spawn_tools,
        )

        configured_subagents = _inject_general_purpose_subagent(
            configured_subagents,
            add_general_purpose_agent=should_add_general_agent,
            resolved_language=resolved_language,
            rails=rails,
            system_prompt=build_agent_identity_prompt(
                language=self._resolve_prompt_language(),
                os_type=self._remote_sandbox_os_type(),
            ),
            # 子 Agent 不得继承 send_file_to_user 等主 Agent 专属工具。
            tools=filter_excluded_spawn_tools(normalized_tool_cards),
            mcps=None,
            model=model,
            skills=None,
            workspace=workspace_obj,
            sys_operation=self._sys_operation,
        ) or None
        return DeepAgentConfig(
            model=model,
            card=agent_card,
            tool_owner_id=self._tool_owner_id(),
            system_prompt=build_agent_identity_prompt(
                language=self._resolve_prompt_language(),
                os_type=self._remote_sandbox_os_type(),
            ),
            context_engine_config=_deep_agent_context_engine_config(config),
            kv_cache_affinity_config=_deep_agent_kv_cache_affinity_config(config, model),
            enable_task_loop=_resolve_enable_task_loop(config, config_base),
            max_iterations=parse_int(config.get("max_iterations"), 15),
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
            enable_read_image_multimodal=_resolve_enable_read_image_multimodal(config, model),
            completion_timeout=resolve_task_loop_completion_timeout(config),
            **_optional_enable_subagent_runtime(
                self._resolve_enable_subagent_runtime(config_base),
            ),
        )

    def _remember_permission_routing(
        self,
        metadata: dict[str, Any] | None = None,
        *,
        request: Any | None = None,
    ) -> None:
        """Cache identity dims used by ``resolve_permission_key`` (one path both editions)."""
        if not is_enterprise():
            self._permission_routing = {}
            return
        from jiuwenswarm.common.request_identity import web_routing_identity

        meta = metadata
        if meta is None and request is not None:
            raw = getattr(request, "metadata", None)
            meta = raw if isinstance(raw, dict) else None
        identity = web_routing_identity(meta)
        routing: dict[str, str] = {}
        for key in ("group_id", "bot_id", "user_id"):
            value = identity.get(key)
            if isinstance(value, str) and value.strip():
                routing[key] = value
        self._permission_routing = routing

    def _permission_key_dims(self) -> dict[str, str | None]:
        """Args for ``resolve_permission_key`` / ``make_key`` (personal → all None)."""
        if not is_enterprise():
            return {"group_id": None, "bot_id": None, "user_id": None}
        routing = self._permission_routing or {}
        return {
            "group_id": routing.get("group_id"),
            "bot_id": routing.get("bot_id"),
            "user_id": routing.get("user_id"),
        }

    def permission_key_dims(self) -> dict[str, str | None]:
        """Public dims for callers outside this class (codecheck G.CLS.11)."""
        return self._permission_key_dims()

    def _update_permission_rail(
        self,
        config_base: dict[str, Any] | None,
        *,
        session_id: str | None = None,
    ) -> None:
        """原地更新已有 PermissionRail 配置，或在首次启用时新建。

        企业版优先使用 Agent template_ref.permissions 模板 body（与模型槽位同级）。
        个人版 / 企业版同一路径；key 仅由 ``resolve_permission_key`` 的入参区分。

        不发布会话级 Manager key / 不持有请求租约：权限只有用户级（三元组或
        ``default``）登记；企业会话 overlay 判定时临时 ``config=``。``session_id``
        仅保留给子类校验等宿主用途，不触发 session publish。
        """
        from jiuwenswarm.agents.harness.common.rails.permissions.permission_key import (
            resolve_permission_key,
        )

        _ = session_id  # 保留形参兼容 Flash 等覆写；不再用于会话级发布
        permission_config = self._resolve_permission_config_for_agent(
            session_id=""
        )
        from jiuwenswarm.agents.harness.common.rails.permissions.permission_runtime import (
            update_permission_config,
        )

        # 组 key 只走 resolve_permission_key；权限未启用且尚无 rail 时不必解析。
        need_key = (
            self._permission_rail is not None
            or bool(permission_config.get("enabled", False))
        )
        wanted_key = (
            resolve_permission_key(**self._permission_key_dims())
            if need_key
            else None
        )
        stale_rail = None
        if self._permission_rail is not None:
            current_key = getattr(self._permission_rail, "permission_key", None)
            if getattr(self._permission_rail, "routing_key", current_key) != wanted_key:
                # Pooled adapters can serve different routing identities over
                # their lifetime. Rebuild instead of failing the whole request,
                # releasing the old manager registration first so it is not
                # leaked.
                logger.info(
                    "[JiuWenSwarmDeepAdapter] _permission_rail key changed "
                    "current=%s wanted=%s; rebuilding",
                    current_key,
                    wanted_key,
                )
                # 旧注册在重建定论后才注销：重建抛错时保留旧 key，在途请求
                # 不会撞上已注销的 key（unregistered -> 全量 DENY）。
                stale_rail = self._permission_rail
                self._permission_rail = None
        if self._permission_rail is not None:
            self._sync_permission_workspace(self._permission_rail)
            update_permission_config(self._permission_rail, permission_config)
            logger.info(
                "[JiuWenSwarmDeepAdapter] _permission_rail config hot-updated key=%s",
                wanted_key,
            )
        else:
            # 【设计契约，勿改回 elif enabled】enabled=false 也必须建轨（S_17 N1）：
            # 总开关裁决下沉 agent_shield 引擎，disabled 配置仅保留
            # always_on_components 白名单判定。若此处跳过建轨，security 将完全不
            # 参与判定、hostguard 随总开关失效（历史缺陷，见 F_02）。建轨失败 →
            # None（与迁仓前一致）；有 stale 时保留旧轨，不抬异常。
            new_rail = self._build_permission_rail_for_agent(
                config=config_base or {},
                llm=self._model,
                model_name=config_base.get("models", {})
                .get("default", {})
                .get("model_client_config", {})
                .get("model_name", "gpt-4")
                if isinstance(config_base, dict)
                else "gpt-4",
            )
            if new_rail is not None:
                self._permission_rail = new_rail
                update_permission_config(self._permission_rail, permission_config)
                logger.info(
                    "[JiuWenSwarmDeepAdapter] _permission_rail newly created key=%s",
                    getattr(self._permission_rail, "permission_key", wanted_key),
                )
                # Keep SkillAuthorizationRail on the same manager key as the
                # permission rail (DENY pre-check without Skill overlay).
                if self._skill_authorization_rail is not None:
                    setattr(
                        self._skill_authorization_rail,
                        "_permission_key",
                        getattr(
                            self._permission_rail,
                            "permission_key",
                            getattr(self._skill_authorization_rail, "_permission_key", None),
                        ),
                    )
                    self._bind_skill_permission_scope_resolver(
                        self._permission_rail, self._skill_authorization_rail
                    )
            elif stale_rail is not None:
                # 重建失败：退回旧轨，避免注销仍在服务的 key。
                self._permission_rail = stale_rail
                stale_rail = None
        if stale_rail is not None and self._permission_rail is not stale_rail:
            # 重建成功后注销旧 key（enabled=false 现在也会建新轨接管服务，
            # 不再有"权限被显式关闭后旧轨空转"的分支）。
            release = getattr(stale_rail, "_release_registration", None)
            if callable(release):
                release()

    def _resolve_permission_config_for_agent(
        self,
        *,
        session_id: str | None = None,
    ) -> dict[str, Any]:
        """解析本 Agent 生效 permissions：企业模板 body 优先，否则 yaml/DB 回落。

        模板 body 仅作为本 Agent 基线，不写入进程级 permissions 缓存；
        企业版在提供 ``session_id`` 时仍叠加会话 overlay。
        """
        template_body = self._agent_permissions_body
        if template_body is None:
            template_body = resolve_permissions_body_from_enterprise(
                self._enterprise_config
            )
            if template_body is not None:
                self._agent_permissions_body = template_body
        if template_body is not None:
            if is_enterprise():
                return merge_session_permissions_overlay(
                    template_body, session_id=session_id
                )
            return copy.deepcopy(template_body)
        if is_enterprise() and session_id is None:
            return get_base_permissions_config()
        return get_effective_permissions_config(session_id=session_id)

    def _resolve_skill_authorization_base_config(self) -> dict[str, Any]:
        """Return this Agent's permission baseline without relying on ContextVar propagation.

        An empty explicit session id keeps session overlays out of the provider result;
        ``SkillAuthorizationRail`` merges the target session overlay separately.
        """
        return self._resolve_permission_config_for_agent(session_id="")

    def _permission_workspace_dir(self) -> Path:
        user_ws = getattr(self, "_user_workspace_dir", None)
        if user_ws is not None:
            return collapse_nested_agent_workspace_dir(
                Path(user_ws) / "agent" / "jiuwenclaw_workspace"
            )
        ws = getattr(self, "_workspace_dir", None)
        if ws:
            return collapse_nested_agent_workspace_dir(ws)
        return collapse_nested_agent_workspace_dir(get_agent_workspace_dir())

    def _sync_permission_workspace(self, rail: Any | None) -> None:
        """把 file_guard.workspace 绑到本 Agent 工作区。

        经 ``set_workspace_root`` 写入已发布配置的 ``runtime.workspace_root``；
        随后的 ``update_config`` / ``set_trusted_dirs`` 会保留该 runtime。
        """
        if rail is None:
            return
        workspace = self._permission_workspace_dir()
        host = getattr(rail, "_host", None)
        if host is not None:
            host.resolve_workspace_dir = self._permission_workspace_dir
        setter = getattr(rail, "set_workspace_root", None)
        if callable(setter):
            try:
                setter(workspace)
            except Exception:
                logger.debug(
                    "[JiuWenSwarmDeepAdapter] permission set_workspace_root failed",
                    exc_info=True,
                )

    def _permission_sessions_dir(self) -> Path:
        """按适配器所属租户解析授权根，不依赖工具协程的 ContextVar 继承。

        ``_user_workspace_dir`` 是该租户 Agent 的根目录；个人版目录还含服务 /
        Agent 命名空间，直接取该根下的会话目录，不按固定租户散列重算路径。
        """
        tenant_root = getattr(self, "_user_workspace_dir", None)
        if tenant_root is not None:
            return Path(tenant_root) / "agent" / "sessions"
        return resolve_tenant_sessions_dir(
            getattr(self, "_workspace_key", "default"),
            service_id=getattr(self, "_env_service_id", "default"),
            agent_id=getattr(self, "_env_agent_id", "default"),
        )

    @staticmethod
    def _permission_rail_factory() -> Any | None:
        """Optional rail class/factory; None → default SkillAuthorization/PermissionInterrupt rail."""
        return None

    def _build_permission_rail_for_agent(
        self,
        config: dict[str, Any] | None = None,
        llm: Any = None,
        model_name: str | None = None,
    ) -> Any | None:
        """冷启动构建 permission rail：注入 Agent 级模板 body + 身份维 key。

        所有 adapter（Deep/Code/Flash）共用此路径；Flash 仅覆盖
        :meth:`_permission_rail_factory` 换成投影子类。
        """
        dims = self._permission_key_dims()
        return build_permission_rail(
            config=config or {},
            options=PermissionRailBuildOptions(
                llm=llm if llm is not None else self._model,
                model_name=model_name,
                permission_config=self._agent_permissions_body,
                resolve_workspace_dir=self._permission_workspace_dir,
                # 该路径仅负责授权模式，不读 ContextVar，也不保存单次 session_id。
                resolve_sessions_dir=self._permission_sessions_dir,
                persist_target_agent_id_provider=self._permissions_persist_target,
                rail_factory=self._permission_rail_factory(),
                group_id=dims.get("group_id"),
                bot_id=dims.get("bot_id"),
                user_id=dims.get("user_id"),
            ),
        )

    def _permissions_persist_target(self) -> str | None:
        return getattr(self, "_permissions_persist_agent_id", None)

    def _lookup_permissions_agent_id(self, request: Any | None = None) -> str | None:
        """标准版 permissions 查找键：request ``extract_ids`` 或 Manager ``_env_agent_id``。

        不使用仅企业版赋值的 ``self._agent_id``。无明确 id 时返回 ``None``（回落全局），
        避免合成 ``"default"`` 误命中 ``agents.default``。进池后若
        ``resolve_control_rpc_tenant`` 重映射，与选中的 AgentManager 使用同一 key。
        """
        extracted = None
        if request is not None:
            try:
                from jiuwenswarm.server.runtime.tenant_agent_pool import TenantAgentPool

                agent_id, _service_id, _workspace_key = TenantAgentPool.extract_ids(request)
                if agent_id:
                    extracted = str(agent_id).strip() or None
            except Exception:  # noqa: BLE001
                raw = getattr(request, "agent_id", None)
                if raw is not None and str(raw).strip():
                    extracted = str(raw).strip()
        env_id = getattr(self, "_env_agent_id", None)
        return lookup_standard_permissions_agent_id(extracted, env_id)

    def _refresh_standard_agent_permissions_body(self, request: Any | None = None) -> None:
        """标准版：按 agent_id 绑定 yaml ``permissions.agents[id]``；未命中清空 Agent base。"""
        if is_enterprise():
            return
        agent_id = self._lookup_permissions_agent_id(request)
        body = resolve_yaml_agent_permissions_body(agent_id)
        if body is not None:
            self._agent_permissions_body = body
            self._permissions_persist_agent_id = agent_id
            return
        self._agent_permissions_body = None
        self._permissions_persist_agent_id = None

    def _bind_agent_permissions_base(self) -> Any:
        """将 Agent 模板 permissions body 绑定到当前 Task（供 snapshot/生效读路径）。"""
        return setup_permissions_agent_base(self._agent_permissions_body)

    def _get_current_agent_rails(
        self, config: dict[str, Any], config_base: dict[str, Any] | None = None
    ) -> tuple[list[Any], list[Any]]:
        """Return rail replacements and rails to retire after configure.

        SkillUseRail, ContextEngineeringRail, and MemoryRail are rebuilt on config reload.
        All other rails read language dynamically from system_prompt_builder.language
        and are updated in-place where needed — they are NOT passed to configure()
        so their existing registered state is preserved without an uninit/init cycle.
        """
        rails_to_unregister: list[Any] = []

        # Apply in-place updates to skill_evolution_rail (no re-init needed).
        if self._skill_evolution_rail is not None:
            self._skill_evolution_rail.update_llm(self._model, self._default_model_name)
            evolution_triggers = get_passive_skill_evolution_triggers(config)
            _set_skill_evolution_triggers(
                self._skill_evolution_rail,
                review_trigger=evolution_triggers["review_trigger"],
                signal_trigger=evolution_triggers["signal_trigger"],
            )

        if self._ttse_rail is not None:
            update_llm = getattr(self._ttse_rail, "update_llm", None)
            if callable(update_llm):
                update_llm(
                    self._model,
                    self._default_model_name or config.get("model_name", "gpt-4"),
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

        if (
            not self._filesystem_rail_enabled_for_profile()
            and self._filesystem_rail is not None
        ):
            rails_to_unregister.append(self._filesystem_rail)

        self._update_permission_rail(config_base)

        skill_credential_rail_newly_created = False
        incoming_skill_envs = config.get("skill_envs", {})
        current_skill_envs = (
            self._skill_credential_injection_rail.get_skill_envs()
            if self._skill_credential_injection_rail is not None
            else None
        )
        new_skill_envs = coalesce_skill_envs(incoming_skill_envs, current_skill_envs)
        if new_skill_envs is not incoming_skill_envs and new_skill_envs:
            logger.info(
                "[JiuWenSwarmDeepAdapter] keeping skill_envs skills=[%s]; "
                "empty YAML/overlay would wipe catalog credentials",
                ", ".join(new_skill_envs.keys()),
            )
            config["skill_envs"] = new_skill_envs
            if isinstance(config_base, dict):
                react_base = config_base.get("react")
                if isinstance(react_base, dict):
                    react_base["skill_envs"] = new_skill_envs
        if self._skill_credential_injection_rail is not None:
            self._skill_credential_injection_rail.update_skill_envs(new_skill_envs)
            logger.info(
                "[JiuWenSwarmDeepAdapter] skill_envs hot-updated for SkillCredentialInjectionRail"
            )
        else:
            self._skill_credential_injection_rail = self._build_skill_credential_injection_rail(
                config
            )
            if self._skill_credential_injection_rail is not None:
                skill_credential_rail_newly_created = True

        # reload 路径遵循本函数的原位更新约定（见 docstring）：limit 变化
        # 原位改写 rail，避免重建实例脱离 agent 注册链（N2）。
        if self._skill_active_state_rail is None:
            self._skill_active_state_rail = self._build_skill_active_state_rail(
                config
            )
        else:
            self._skill_active_state_rail.update_stale_invoke_limit(
                resolve_stale_invoke_limit(config)
            )

        progressive_tool_rail = None
        if "tool_lazy_load" in config:
            old_progressive_tool_rail = self._progressive_tool_rail
            progressive_tool_rail = self._build_progressive_tool_rail(config)
            if progressive_tool_rail is not None:
                self._progressive_tool_rail = progressive_tool_rail
                # Rebuild wipes rail-local OfficeClaw pins; re-sync from the
                # still-active request registration so concurrent schedule
                # creates do not invoke unbound / foreign MCP tools.
                active_mcp = self._active_office_claw_mcp
                if active_mcp is not None:
                    self._sync_office_claw_allowlist_to_progressive_rail(
                        active_mcp.tool_ids,
                        delivery_thread_id=_office_claw_thread_id_from_tools(
                            list(active_mcp.tool_instances)
                        ),
                        invocation_id=active_mcp.invocation_id or None,
                    )
                _sync_context_assemble_tool_allowlist(
                    self._context_assemble_rail,
                    progressive_tool_rail,
                )
            elif old_progressive_tool_rail is not None:
                rails_to_unregister.append(old_progressive_tool_rail)
                _sync_context_assemble_tool_allowlist(
                    self._context_assemble_rail,
                    None,
                )

        # 统一工具开关热更新：重建式（与 ProgressiveToolRail 一致）。
        # 旧 rail uninit 时回滚它注销的工具（重新注册），新 rail init 再按新名单注销。
        disabled_tools_rail = None
        disabled_tools_configured = "disabled_tools" in config
        if disabled_tools_configured:
            old_disabled_tools_rail = self._disabled_tools_rail
            disabled_tools_rail = self._build_disabled_tools_rail(config)
            if old_disabled_tools_rail is not None:
                rails_to_unregister.append(old_disabled_tools_rail)
            self._disabled_tools_rail = disabled_tools_rail
            # Keep ContextAssemble tools-prompt hide-list in sync without rebuild.
            assemble = self._context_assemble_rail
            if assemble is not None and hasattr(assemble, "update_disabled_tools"):
                try:
                    assemble.update_disabled_tools(
                        list(getattr(disabled_tools_rail, "_disabled_tools", ()) or ())
                        if disabled_tools_rail is not None
                        else []
                    )
                except Exception as exc:
                    logger.warning(
                        "[JiuWenSwarmDeepAdapter] ContextAssembleRail "
                        "update_disabled_tools failed: %s",
                        exc,
                    )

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
        if self._permission_rail is not None:
            rails_list.append(self._permission_rail)
        if progressive_tool_rail is not None:
            rails_list.append(progressive_tool_rail)
        if disabled_tools_rail is not None:
            rails_list.append(disabled_tools_rail)
        elif not disabled_tools_configured and self._disabled_tools_rail is not None:
            rails_list.append(self._disabled_tools_rail)
        if skill_credential_rail_newly_created and self._skill_credential_injection_rail is not None:
            rails_list.append(self._skill_credential_injection_rail)
        if self._skill_active_state_rail is not None:
            rails_list.append(self._skill_active_state_rail)
        return rails_list, rails_to_unregister

    def _runtime_agent_scope_id(self) -> str:
        """Return AgentCard / tool-owner base id for this adapter.

        Community keeps the stable ``_AGENT_CARD_ID`` so checkpointer keys stay
        constant. Enterprise scopes by service/agent to avoid
        cross-tenant card/tool collisions.
        """
        if not is_enterprise():
            return _AGENT_CARD_ID
        agent_id = str(self._agent_id or "").strip()
        service_id = str(self._service_id or "").strip()
        if service_id and agent_id:
            return f"{service_id}_{agent_id}"
        return agent_id or _AGENT_CARD_ID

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
        card_id = self._runtime_agent_scope_id()
        if self._is_session_scoped_adapter:
            return f"{card_id}_s_{_session_adapter_key(self._parent_session_id)}"
        return f"{card_id}_root"


    def _register_deepresearch_tool_cards(self, tool_cards: list[Any]) -> None:
        """Register the formal DeepResearch surface as process-shared tools."""
        registered_cards = [
            self._register_shared_tool(tool).card
            for tool in get_deepresearch_tools()
        ]
        tool_cards.extend(registered_cards)

    def _append_extra_tool_cards(self, tool_cards: list[Any]) -> None:
        """Append extra tools loaded from AGENT_EXTRA_TOOLS to ``tool_cards``.

        Non-invasive tool extension mirroring ``AGENT_EXTRA_RAILS`` (see
        ``_load_extra_tools_from_env``): enterprise only, semicolon-separated
        module paths, each exposing ``register_tools()``. Every tool is
        registered process-shared (``_register_shared_tool``) and its card
        joins ``tool_cards``, so it flows through the same config pipeline as
        builtin tools (model visibility, ``disabled_tools`` filtering).

        Isolation: a tool without a card name, a name conflicting with an
        already-collected card, or a failing registration is logged and
        skipped — one bad extension tool never blocks the agent build nor
        the remaining tools (same convention as the vision/audio/extension
        registration blocks above).

        Args:
            tool_cards: Cards collected so far by ``_get_tool_cards``; extra
                cards are appended in place.
        """
        existing_names = {card.name for card in tool_cards}
        for tool in _load_extra_tools_from_env():
            tname = getattr(getattr(tool, "card", None), "name", "")
            if not tname:
                logger.warning(
                    "[JiuWenSwarmDeepAdapter] extra tool without card.name, skip"
                )
                continue
            if tname in existing_names:
                logger.warning(
                    "[JiuWenSwarmDeepAdapter] extra tool '%s' conflicts with existing tool, skip",
                    tname,
                )
                continue
            try:
                registered = self._register_shared_tool(tool)
            except Exception as exc:
                logger.warning(
                    "[JiuWenSwarmDeepAdapter] extra tool '%s' registration failed: %s",
                    tname,
                    exc,
                )
                continue
            tool_cards.append(registered.card)
            existing_names.add(tname)

    async def _get_tool_cards(self, agent_id: str):
        """Get tool cards."""
        tool_cards = []

        for wtool in [wiki_ingest, wiki_query, wiki_lint]:
            registered = self._register_shared_tool(wtool)
            tool_cards.append(registered.card)

        if not is_enterprise():
            try:
                for lh_tool in get_long_horizon_tools(
                    language=self._resolve_runtime_language()
                ):
                    registered = self._register_shared_tool(lh_tool)
                    tool_cards.append(registered.card)
                logger.info("[JiuWenSwarmDeepAdapter] long_horizon_task tool registered")
            except Exception as exc:
                logger.warning(
                    "[JiuWenSwarmDeepAdapter] long_horizon_task tool registration failed: %s",
                    exc,
                )

        from jiuwenswarm.agents.harness.common.tools.web_search.content_cache import (
            get_agent_cache_registry,
        )

        content_cache = await get_agent_cache_registry().get_cache(agent_id)
        for tool_instance in build_jiuwen_harness_named_web_tools(
            agent_id=agent_id,
            language=self._resolve_runtime_language(),
            cache=content_cache,
        ):
            registered = self._register_agent_owned_tool(tool_instance, agent_id)
            tool_cards.append(registered.card)

        self._vision_tools = []
        self._vision_tools_registered = False
        if self._vision_model_config is not None:
            try:
                for tool in create_vision_tools(
                    language=self._resolve_runtime_language(),
                    vision_model_config=self._vision_model_config,
                    agent_id=agent_id,
                    operation=self._sys_operation,
                ):
                    registered = self._register_agent_owned_tool(tool, agent_id)
                    tool_cards.append(registered.card)
                    self._vision_tools.append(registered)
                self._vision_tools_registered = bool(self._vision_tools)
            except Exception as exc:
                self._vision_tools = []
                logger.warning(
                    "[JiuWenSwarmDeepAdapter] vision tools registration failed: %s",
                    exc,
                )

        self._audio_tools = []
        self._audio_tools_registered = False
        try:
            self._audio_tools = []
            for tool in self._iter_runtime_audio_tools(agent_id):
                registered = self._register_agent_owned_tool(tool, agent_id)
                tool_cards.append(registered.card)
                self._audio_tools.append(registered)
            self._audio_tools_registered = bool(self._audio_tools)
        except Exception as exc:
            self._audio_tools = []
            logger.warning(
                "[JiuWenSwarmDeepAdapter] audio tools registration failed: %s",
                exc,
            )

        self._video_tool_registered = False
        if self._video_model_config:
            try:
                registered = self._register_shared_tool(video_understanding)
                tool_cards.append(registered.card)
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
                registered = self._register_shared_tool(generate_image)
                tool_cards.append(registered.card)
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
                send_message,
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
            ]
            try:
                for xt in _xiaoyi_tools:
                    registered = self._register_shared_tool(xt)
                    tool_cards.append(registered.card)
                self._xiaoyi_phone_tools_registered = True
                logger.info(
                    "[JiuWenSwarmDeepAdapter] %d xiaoyi phone tools registered", len(_xiaoyi_tools)
                )
            except Exception as exc:
                logger.warning(
                    "[JiuWenSwarmDeepAdapter] xiaoyi phone tools registration failed: %s", exc
                )

        try:
            skill_toolkit = SkillToolkit(
                manager=self._skill_manager,
                service_id=self._service_id,
                agent_id=self._agent_id,
                on_installed_skills_changed=self._on_installed_skills_changed,
            )
            skill_tool_names: list[str] = []
            for tool in skill_toolkit.get_tools():
                registered = self._register_shared_tool(tool)
                tool_cards.append(registered.card)
                skill_tool_names.append(registered.card.name)
            logger.info(
                "[JiuWenSwarmDeepAdapter] SkillToolkit registered: tools=%s",
                skill_tool_names,
            )
        except Exception as exc:
            logger.warning("[JiuWenSwarmDeepAdapter] skill tools registration failed: %s", exc)

        if is_skill_retrieval_enabled():
            try:
                self._skill_retrieval_tools = self._create_skill_retrieval_tools()
                skill_retrieval_tool_names: list[str] = []
                for tool in self._skill_retrieval_tools:
                    registered = self._register_shared_tool(tool)
                    tool_cards.append(registered.card)
                    skill_retrieval_tool_names.append(registered.card.name)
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
                registered = self._register_shared_tool(tool)
                tool_cards.append(registered.card)
                symphony_tool_names.append(registered.card.name)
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

        # acp_chat: forward prompts to external stdio ACP agents (see acp_agents in config.yaml)
        try:
            acp_cfg = get_config().get("acp_agents")
            if isinstance(acp_cfg, dict) and acp_cfg:
                registered = self._register_shared_tool(acp_chat)
                tool_cards.append(registered.card)
                logger.info("[JiuWenSwarmDeepAdapter] acp_chat tool registered")
        except Exception as exc:
            logger.warning("[JiuWenSwarmDeepAdapter] acp_chat registration failed: %s", exc)

        self._register_deepresearch_tool_cards(tool_cards)

        # 动态加载环境变量配置的非侵入式工具扩展（AGENT_EXTRA_TOOLS，仅企业版）
        self._append_extra_tool_cards(tool_cards)

        return tool_cards

    def _build_cron_tools(self) -> list[Any]:
        """Build cron tools from the shared runtime bridge."""
        return self._cron_runtime.build_tools(
            context=self._runtime_cron_tool_context,
            agent_id=self._tool_owner_id(),
            language=self._resolve_runtime_language(),
            service_id=getattr(self, "_env_service_id", None),
            tenant_agent_id=getattr(self, "_env_agent_id", None),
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

        A True skip still runs checkpoint setup, env overlay, dotenv, and
        enterprise config/model merge so the config snapshot
        (``_config_base_cache``, agent/project/workspace overrides) is
        populated. It returns before multimodal refresh, skill prebuilt
        sync, prompt layout, and DeepAgent construction. Do not add more
        work in front of the skip; put it on the ``ensure_instance`` path.

        Returns:
            True when ``create_instance`` should leave ``self._instance`` unset.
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
                config_base=self._config_base_cache,
            )
            return self._instance

    async def _prepare_instance_config_and_checkpoint(
        self, config_base: dict[str, Any] | None,
    ) -> dict[str, Any] | None:
        await self.set_checkpoint()
        return config_base

    async def create_instance(
        self,
        config: dict[str, Any] | None = None,
        *,
        mode: str = "agent",
        sub_mode: str = None,
        config_base: dict[str, Any] | None = None,
    ) -> None:
        """初始化 DeepAgent 实例.

        Args:
            config: 可选配置，支持以下字段：
                - agent_name: Agent 名称，默认 "main_agent"。
                - workspace_dir: 工作区目录，默认 "workspace/agent"。
                - enabled_skills: Skill 白名单目录名。
                - request: 可选 AgentRequest（创建时按 params 加载企业配置并合并模型）。
                - 其余字段透传给 DeepAgentConfig。
            mode: 实例化模式，默认 "agent"，使用 create_deep_agent。
            sub_mode: 子模式
        """
        self._session_instance_config = dict(config or {}) if isinstance(config, dict) else None
        self._session_instance_mode = mode
        self._session_instance_sub_mode = sub_mode

        bootstrap_request = None
        if isinstance(config, dict):
            bootstrap_request = config.get("request")
        _rid = getattr(bootstrap_request, "request_id", None) or _LLM_TRACE_REQUEST_ID.get() or "?"

        config_base = await self._prepare_instance_config_and_checkpoint(config_base)
        await asyncio.sleep(0)

        self._dreaming_mode = mode if mode and mode.startswith("agent") else "agent"
        self._instance_overrides = dict(config or {}) if isinstance(config, dict) else {}
        # Bind tenant tip before get_config/_create_model. Without this, session
        # adapters resolve ${API_KEY}/${MODEL_NAME} from process/.env placeholders
        # (your-model-name) instead of the synced office tip bag.
        ns_token, overlay_token, wk_token = self._bind_request_env_overlay()
        try:
            load_dotenv_runtime(dotenv_path=get_env_file(), override=True)
            incoming_config_base = config_base
            config_base = _resolve_instance_config_base(config_base)
            config_base = coalesce_config_skill_envs(
                config_base,
                incoming_config_base if isinstance(incoming_config_base, dict) else self._config_base_cache,
            )
            # 企业版：create_instance 时可带 request，按 params 加载企业配置并合并模型
            bootstrap_request = self._instance_overrides.pop("request", None)
            result = await self._load_enterprise_config(
                bootstrap_request,
                base=config_base,
            )
            config_base = result.config
            if not is_enterprise():
                self._refresh_standard_agent_permissions_body(bootstrap_request)
            # OfficeAce memory：从 bootstrap request 提取业务对话 thread_id，
            # 供 _build_external_memory_rail 透传给 provider.sync_turn 上报
            # pc-threads/{thread_id}/messages。凭据不再走 per-session runtime_config
            # ——provider 直接读 config/env（无 pre-session 级别）。
            if bootstrap_request is not None:
                _btid = getattr(bootstrap_request, "thread_id", None)
                if isinstance(_btid, str) and _btid:
                    self._parent_thread_id = _btid
            # 与模型槽位一致：Agent 级 permissions 模板在构建 rail 前绑定到 Task
            token_perm_agent = self._bind_agent_permissions_base()
            try:
                config = config_base.get("react", {}).copy()
                completion_timeout = resolve_task_loop_completion_timeout(config)
                self._config_base_cache = config_base.copy()
                self._startup_config_base = config_base.copy()
                self._config_cache = config.copy()
                self._agent_name = self._instance_overrides.get(
                    "agent_name", config.get("agent_name", "main_agent")
                )
                self._project_dir = self._instance_overrides.get(
                    "project_dir", config.get("project_dir")
                )
                # Keep constructor-injected tenant workspace by default.
                # Apply create_instance(config) workspace_dir before skill
                # prebuilt sync so skills land where this instance will run.
                configured_workspace = self._instance_overrides.get("workspace_dir")
                if configured_workspace is not None:
                    self._workspace_dir = configured_workspace

                if self._skip_own_instance_build():
                    await asyncio.sleep(0)
                    return

                self._refresh_multimodal_configs(config_base)

                if (
                    is_skill_prebuilt_tenant(self._agent_id, self._service_id)
                    and self._enterprise_config is not None
                ):
                    enterprise_skills: list[dict[str, Any]] = (
                        getattr(self._enterprise_config, "skill_prebuilt", None) or []
                    )
                    skill_config = parse_agent_skill_prebuilt(
                        self._agent_id, self._service_id, enterprise_skills
                    )
                    sync_result = await SkillPrebuiltSynchronizer(
                        self._workspace_dir,
                        self._service_id,
                        self._agent_id,
                        skill_manager=self._skill_manager,
                    ).sync(skill_config)
                    if sync_result.errors:
                        logger.warning(
                            "[SkillPrebuilt] sync partial errors: agent_id=%s service_id=%s errors=%s",
                            self._agent_id,
                            self._service_id,
                            sync_result.errors,
                        )
                    if sync_result.enabled_skill_dirs is not None:
                        self._enabled_skills = [
                            str(name) for name in sync_result.enabled_skill_dirs if str(name).strip()
                        ]
                    # 预置 Skill 名快照：供动态授权 trust 判定（approve_session 仅内置可选）。
                    self._prebuilt_skills = {
                        str(name).strip()
                        for name in (sync_result.prebuilt_skill_dirs or [])
                        if str(name).strip()
                    }
                self._log_active_model_on_startup(phase=f"create_instance:{mode}")
                try:
                    model = self._create_model(config_base)
                except Exception as exc:
                    logger.error(
                        "[JiuWenSwarmDeepAdapter] create_instance 模型初始化失败(%s): %s",
                        mode,
                        exc,
                    )
                    raise
                if self._is_session_scoped_adapter:
                    await self._try_init_a2x_client(config_base)
                agent_card = AgentCard(name=self._agent_name, id=self._runtime_agent_scope_id())

                # sys_operation 必须先于 _get_tool_cards 解析：vision 等多模态工具在
                # _get_tool_cards 里创建实例时要透传 self._sys_operation，晚于此处赋值
                # 的话工具只能拿到 None，沙箱读图能力会静默丢失。
                sys_operation = self._create_sys_operation()
                if sys_operation is None:
                    raise RuntimeError("sys_operation is not available, maybe task is not running")

                self._sys_operation = sys_operation

                tool_cards = await self._get_tool_cards(self._tool_owner_id())
                self._tool_cards = tool_cards
                logger.info("[JiuWenSwarmDeepAdapter] Agent card id: %s", agent_card.id)
                await asyncio.sleep(0)

                # 权限护栏由 openjiuwen PermissionInterruptRail + ToolPermissionHost 接管；
                # 无需初始化 jiuwenswarm 内置 PermissionEngine（已弃用）。

                rails_list = self._build_agent_rails(config, config_base, mode=mode)
                configured_subagents, should_add_general_agent = self._build_configured_subagents(
                    model, config, config_base
                )
                should_enable_general_agent = should_add_general_agent and (
                    sub_mode == "plan" or (isinstance(mode, str) and mode.startswith("agent"))
                )
                from openjiuwen.extensions.observability.demand import (
                    get_trajectory_span_processor,
                )

                common_kwargs = dict(
                    model=model,
                    card=agent_card,
                    tool_owner_id=self._tool_owner_id(),
                    system_prompt=build_agent_identity_prompt(
                        language=self._resolve_prompt_language(),
                        os_type=self._remote_sandbox_os_type(),
                    ),
                    tools=tool_cards if tool_cards else [],
                    subagents=configured_subagents,
                    rails=rails_list if rails_list else [],
                    enable_task_loop=_resolve_enable_task_loop(config, config_base),
                    add_general_purpose_agent=should_enable_general_agent,
                    max_iterations=parse_int(config.get("max_iterations"), 15),
                    workspace=self._build_agent_workspace(),
                    sys_operation=sys_operation,
                    language=self._resolve_runtime_language(),
                    auto_create_workspace=is_enterprise(),
                    trajectory_span_processor=get_trajectory_span_processor(),
                )

                # agent_ras YAML passthrough (Agent RAS owns loop detection / recovery).
                common_kwargs.update(_agent_ras_kwargs_from_config(config_base))
                common_kwargs.update(
                    _optional_enable_subagent_runtime(
                        self._resolve_enable_subagent_runtime(config_base),
                    )
                )

                self._instance = create_deep_agent(
                    **common_kwargs,
                    context_engine_config=_deep_agent_context_engine_config(config),
                    kv_cache_affinity_config=_deep_agent_kv_cache_affinity_config(config, model),
                    vision_model_config=self._vision_model_config,
                    audio_model_config=self._audio_model_config,
                    enable_read_image_multimodal=_resolve_enable_read_image_multimodal(config, model),
                    enable_llm_retry_rail=((config_base.get("execution_guard") or {}).get("llm_retry_rail") or {}).get(
                        "enabled", False
                    ),
                    completion_timeout=completion_timeout,
                )
                self._bind_subagent_model_resolver()
                self._bind_subagent_authorization_wiring()
                self._bind_subagent_runtime_config(config_base)
                self._bind_subagent_ttse_wiring()

                _apply_llm_io_trace_patch()

                # AGENT_FILE_READ_BACKEND=local：读盘 rail 切本地 sysop；宿主机先建工作区
                _t_sysop_apply0 = time.monotonic()
                self._apply_local_sysop_to_all_rails()
                await self._init_workspace_on_host()
                self._apply_local_sysop_to_all_rails()

                await asyncio.sleep(0)
                await self._instance.ensure_initialized()
                self._apply_local_sysop_to_all_rails()
                # DLL 沙箱：在会话级 Agent 的 invoke/stream 上绑定运行时 Guard。
                # 仅个人版 Windows 生效；企业 Linux 连模块都不导入（其 dll_guard
                # 顶层依赖 ctypes.wintypes，非 Windows 导入即失败）。
                if (
                    self._is_session_scoped_adapter
                    and sys.platform == "win32"
                    and is_dll_sandbox_enabled()
                ):
                    from jiuwenswarm.server.runtime.runtime_guard import assemble_guarded_agent

                    assemble_guarded_agent(
                        self._instance,
                        session_id=self._parent_session_id,
                        permission_rail=lambda: self._permission_rail,
                        workspace=str(self._project_dir or self._workspace_dir or ""),
                    )
                logger.info(
                    "[SandboxPerf] rail_sysop_bind+ensure_init: request_id=%s agent=%s "
                    "backend=%s elapsed_ms=%.1f",
                    _rid,
                    self._agent_name,
                    get_agent_file_read_backend(),
                    (time.monotonic() - _t_sysop_apply0) * 1000,
                )
                initial_runtime_workspace = self._project_dir or str(
                    get_default_project_session_workspace_dir()
                )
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
                    "[JiuWenSwarmDeepAdapter] 初始化完成: agent_name=%s, mode=%s, sub_mode=%s",
                    self._agent_name,
                    mode,
                    sub_mode,
                )
                logger.info(
                    "[latency] stage=1 name=init request_id=%s",
                    _LLM_TRACE_REQUEST_ID.get() or "-",
                )
                mark_request_stage(_LLM_TRACE_REQUEST_ID.get(), "init")

                # 加载已激活的 packages（skills, rails, tools）
                await self._load_active_packages()
                await self._load_rsi_active_harness()
                await asyncio.sleep(0)

                self._sync_preinstance_runtime_tools_to_ability_manager()
                self._sync_multimodal_tools_for_runtime()
                await asyncio.to_thread(self._init_skill_turbo_tool)

                # 动态加载用户自定义的 Rail 扩展
                await self.load_user_rails()
                self._register_extension_tools()
            finally:
                reset_permissions_agent_base(token_perm_agent)
        finally:
            self._reset_request_env_bindings(ns_token, overlay_token, wk_token)

    def _register_extension_tools(self) -> None:
        """将 ExtensionRegistry 登记的扩展本地工具挂到 Runner 与 ability_manager。"""
        if self._instance is None:
            return
        try:
            from jiuwenswarm.extensions.registry import ExtensionRegistry
            from jiuwenswarm.extensions.sdk.local_tool_builder import make_extension_tools

            ext_reg = ExtensionRegistry.get_instance()
            existing_ext_tool_names: set[str] = {
                ab.name
                for ab in self._instance.ability_manager.list()
                if isinstance(ab, ToolCard)
            }
            for ext_tool in make_extension_tools(ext_reg.extension_local_tool_entries):
                tname = ext_tool.card.name
                tid = ext_tool.card.id
                if tname in existing_ext_tool_names:
                    logger.warning(
                        "[JiuWenSwarmDeepAdapter] extension tool name conflicts with existing tool, skip: %s",
                        tname,
                    )
                    continue
                try:
                    self._register_shared_tool(ext_tool)
                    self._instance.ability_manager.add(ext_tool.card)
                    existing_ext_tool_names.add(tname)
                    logger.info(
                        "[JiuWenSwarmDeepAdapter] extension tool add success, name: %s id: %s",
                        tname,
                        tid,
                    )
                except Exception as exc:
                    logger.warning(
                        "[JiuWenSwarmDeepAdapter] extension tool register failed (%s): %s",
                        tname,
                        exc,
                    )
        except RuntimeError:
            logger.warning(
                "[JiuWenSwarmDeepAdapter] ExtensionRegistry unavailable, skip extension tools"
            )

    async def load_user_rails(self) -> None:
        """动态加载用户自定义的 Rail 扩展."""
        try:
            manager = get_rail_manager(RuntimeScopeKey.from_adapter(self))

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
        clear_embed_config_db_cache()
        clear_memory_config_db_cache()
        from jiuwenswarm.common.config_provider import refresh_config_source

        await refresh_config_source()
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
        clear_task_memory_service()

        # env_overrides 已由上层 agent_manager 通过 stage_env_overrides +
        # _bind_request_env_overlay 写入 tip bag / overlay，不再直接写入
        # os.environ，避免 Track B 值同时存在于 os.environ 和 tip bag 中。

        if config_base is None:
            config_base = get_config()
        elif not isinstance(config_base, dict):
            raise TypeError("config_base must be a dict when provided")
        else:
            # Sparse officeclaw snapshots omit template keys (e.g. react.ttse).
            # Match create_instance so _config_cache keeps the same defaults.
            config_base = _resolve_instance_config_base(config_base)

        live_skill_envs = (
            self._skill_credential_injection_rail.get_skill_envs()
            if self._skill_credential_injection_rail is not None
            else None
        )
        previous_for_skill_envs = (
            {"react": {"skill_envs": live_skill_envs}}
            if live_skill_envs
            else self._config_base_cache
        )
        config_base = coalesce_config_skill_envs(config_base, previous_for_skill_envs)

        # 同步扩展配置到 ExtensionRegistry
        # Gateway 已解密 extension_security_configs，AgentServer 直接使用明文
        try:
            from jiuwenswarm.extensions.registry import ExtensionRegistry
            registry = ExtensionRegistry.get_instance()
            registry.update_config(config_base)
            logger.info("[JiuWenSwarm] Extension config synced to Registry")
        except Exception as exc:
            logger.warning("[JiuWenSwarm] ExtensionRegistry update failed: %s", exc)

        routing = getattr(self._enterprise_config, "routing", None)
        refresh_request = None
        if routing is not None:
            refresh_request = AgentRequest(
                request_id="enterprise-config-refresh",
                channel_id="default",
                req_method=ReqMethod.AGENT_RELOAD_CONFIG,
                params=routing.as_dict(),
            )
        try:
            result = await self._load_enterprise_config(refresh_request, base=config_base)
        except Exception:
            logger.warning("config reload failed; retaining cached policy", exc_info=True)
            result = await self._load_enterprise_config(None, base=config_base)
        config_base = result.config
        # A lazy root also publishes this snapshot to future session adapters.
        # Reject invalid deadlines before replacing their last valid config.
        resolve_task_loop_completion_timeout(config_base.get("react", {}))
        self._config_base_cache = config_base.copy()
        self._startup_config_base = config_base.copy()
        self._refresh_multimodal_configs(config_base)

        self._config_cache = config_base.get("react", {}).copy()
        self._install_file_soft_delete()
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
        *,
        _force_apply: bool = False,
    ) -> ReloadResult:
        """从 config.yaml 重新加载配置，通过 DeepAgent.configure() 热更新当前实例（不新建 DeepAgent）。

        DeepAgent.configure() 现在自动处理 rail 生命周期：保留旧已注册 rails 的注销上下文，
        并在下次 _ensure_initialized() 时先卸载旧回调，再注册新的 rails。

        When the adapter is busy, stores a pending reload and returns deferred=True
        (unless ``_force_apply``). Env overrides live in tip bags; configure runs
        under a sealed task overlay so Track B is not written to os.environ.

        Args:
            config_base: 可选的完整配置快照；传入时优先使用它而不是读取本地 config.yaml。
            env_overrides: 可选的环境变量增量；仅覆盖请求中出现的 key。
            target_session_id: 可选的目标 session id；传入时仅级联热更新该 session adapter。
            _force_apply: Bypass busy check (pending drain / authoritative apply).
        """
        target_sid = str(target_session_id or "").strip() or None
        if self._is_session_scoped_adapter and target_sid:
            own_sid = _session_adapter_key(self._parent_session_id)
            if own_sid != _session_adapter_key(target_sid):
                logger.debug(
                    "[JiuWenSwarmDeepAdapter] skip scoped reload for unrelated session: target=%s self=%s",
                    target_sid,
                    own_sid,
                )
                return ReloadResult(applied=True)

        # Session-scoped adapters that are mid-request defer configure.
        if self._is_session_scoped_adapter and not _force_apply:
            pending = (config_base, env_overrides)
            if self._adapter_is_working():
                self._pending_reload = pending
                logger.info(
                    "[JiuWenSwarmDeepAdapter] reload deferred (session busy): session=%s",
                    self._parent_session_id,
                )
                return ReloadResult(deferred=True)
            async with self._reload_lock:
                if self._adapter_is_working():
                    self._pending_reload = pending
                    return ReloadResult(deferred=True)
                self._pending_reload = None
        elif _force_apply:
            self._pending_reload = None

        if self._instance is None:
            if self._is_session_scoped_adapter:
                raise RuntimeError("JiuWenSwarmDeepAdapter 未初始化，请先调用 create_instance()")
            # Root adapter whose lazily-built DeepAgent nobody has needed yet:
            # it has nothing of its own to reconfigure, but the cached config
            # snapshot still has to move forward and the live session adapters
            # still have to be reloaded.
            ns_token, overlay_token, wk_token = self._bind_request_env_overlay(env_overrides)
            try:
                config_base = await self._apply_reload_config_snapshot(config_base, env_overrides)
                await self._fan_out_reload_to_session_adapters(config_base, env_overrides, target_sid)
            finally:
                self._reset_request_env_bindings(ns_token, overlay_token, wk_token)
            logger.info(
                "[JiuWenSwarmDeepAdapter] 配置已热更新（root 实例未构建，仅刷新缓存并级联 session adapter）"
            )
            return ReloadResult(applied=True)

        ns_token, overlay_token, wk_token = self._bind_request_env_overlay(env_overrides)
        try:
            # TaskMemory: clear when env keys that feed the fingerprint change.
            if env_touches_task_memory(env_overrides):
                clear_task_memory_service()

            # Shared skill dirs / ENABLED_SKILLS from tip: rebuild SkillUseRail so
            # OfficeClaw office-claw-skills become visible after sync/reload.
            if env_touches_shared_skills_dirs(env_overrides):
                self._skill_rail = None
                logger.info(
                    "[JiuWenSwarmDeepAdapter] shared skills env changed; SkillUseRail will rebuild"
                )

            config_base = await self._apply_reload_config_snapshot(config_base, env_overrides)
            config = self._config_cache.copy()

            model = self._create_model(config_base)
            if self._is_session_scoped_adapter:
                await self._try_init_a2x_client(config_base, reload=True)
                self._sync_a2x_runtime_state()
            self._agent_name = self._instance_overrides.get("agent_name", config.get("agent_name", "main_agent"))
            agent_card = AgentCard(name=self._agent_name, id=self._runtime_agent_scope_id())
            self._sync_multimodal_tools_for_runtime()
            self._sync_paid_search_tool_for_runtime()
            self._sync_symphony_tools_for_runtime(config_base)
            self._sync_skill_retrieval_tools_for_runtime(config_base)
            await self._sync_skill_retrieval_prompt_rail_for_runtime(config_base)

            rails_list, rails_to_unregister = self._get_current_agent_rails(
                config, config_base
            )

            # 加载用户自定义的 Rail 扩展
            await self.load_user_rails()

            # 双保险：即便 DisabledToolsRail 时序未注销，deep_cfg 的 tool_cards 也先剔除黑名单。
            disabled_names = set(
                resolve_string_or_list_config(config.get("disabled_tools"))
            )
            if disabled_names and self._tool_cards:
                filtered_tool_cards = [
                    card for card in self._tool_cards
                    if getattr(card, "name", None) not in disabled_names
                ]
            else:
                filtered_tool_cards = self._tool_cards if self._tool_cards else []

            deep_cfg = self._make_deep_agent_config(
                model=model,
                config=config,
                config_base=config_base,
                agent_card=agent_card,
                tool_cards=filtered_tool_cards,
                rails=rails_list,
            )
            omitted_fields, reload_fingerprints = self._omit_unchanged_reload_fields(deep_cfg)
            try:
                self._instance.configure(deep_cfg)
            finally:
                _restore_omitted_reload_fields(deep_cfg, omitted_fields)

            # configure() 把旧 rail 移入 _stale_rails、新 rail 入 _pending_rails 并
            # 置 _initialized=False，但真正的换装（unregister stale + init pending
            # 进 dispatch 列表）在 _ensure_initialized 中懒触发，其入口仅在
            # invoke/stream。office 服务路径不走 invoke/stream，导致换装永不执行、
            # 旧 SkillUseRail 继续服务、新装 skill 对运行中会话不可见。此处显式
            # 触发换装，与创建期 ensure_initialized() 调用一致；_needs_workspace_init
            # 守卫重 init，已初始化的工作区不会重建，无长阻塞。
            await self._instance.ensure_initialized()

            first_unregister_error: Exception | None = None
            rail_cache_attrs = (
                "_progressive_tool_rail",
                "_filesystem_rail",
                "_disabled_tools_rail",
            )
            for rail in rails_to_unregister:
                try:
                    await self._instance.unregister_rail(rail)
                except Exception as exc:
                    if first_unregister_error is None:
                        first_unregister_error = exc
                    logger.warning(
                        "[JiuWenSwarmDeepAdapter] %s unregister on reload failed: %s",
                        type(rail).__name__,
                        exc,
                    )
                    continue
                for attr_name in rail_cache_attrs:
                    if getattr(self, attr_name, None) is rail:
                        setattr(self, attr_name, None)
                        break
                logger.info(
                    "[JiuWenSwarmDeepAdapter] %s unregistered on reload",
                    type(rail).__name__,
                )

            await self._reconcile_evolution_rails()
            # configure() rebuilds ability_manager from tool_cards; multimodal tools
            # registered before configure are dropped — re-sync after configure.
            self._sync_multimodal_tools_for_runtime()
            self._commit_reload_fingerprints(reload_fingerprints)
            self._sync_active_evolution_review_agent_after_reload()

            await self._sync_mcp_servers_for_runtime(config_base, tag="agent.reload")

            await self._fan_out_reload_to_session_adapters(config_base, env_overrides, target_sid)

            # 主动刷新 memory rail（不等下次请求的 _update_rails_for_mode）：
            # 让 embedding 配置变更立即走指纹检测 + 重建 rail + 延时重索引。
            # 若从未处理过请求（_last_mode 为 None，如冷启动后首次 reload），退化为默认 agent。
            try:
                mode = self._last_mode or "agent"
                await self._handle_memory_rail_by_config(mode)
                await self._handle_external_memory_rail_by_config()
                await self._handle_office_ace_user_profile_rail_by_config()
            except Exception as e:
                logger.warning(
                    "[JiuWenSwarmDeepAdapter] memory rail refresh on reload failed: %s", e
                )
            # register_rail 会把记忆通道绑回沙箱，热更新后也要把只读切回本地。
            self._rebind_late_read_rails_to_local()

            if first_unregister_error is not None:
                raise first_unregister_error

            logger.info("[JiuWenSwarmDeepAdapter] 配置已热更新（configure），未重启进程")
            return ReloadResult(applied=True)
        finally:
            self._reset_request_env_bindings(ns_token, overlay_token, wk_token)

    _TENANT_TRIPLE_FIELDS = ("agent_id", "service_id", "workspace_key")

    @classmethod
    def _request_carries_tenant_triple(cls, request: Any) -> bool:
        """True only when the request actually names a tenant scope.

        ``TenantAgentPool.extract_ids`` normalizes missing/blank fields to
        ``"default"``, and ``resolve_tenant_agent_root_dir`` only consults the
        bound agent root when **all** scope fields are ``None``. So calling the
        resolver for a request with no tenant fields would silently resolve the
        ``default`` tenant instead of returning "unknown" — which would put
        ``chat.file`` in a *different* tenant than the rest of the turn's events
        (those read the bound ContextVar via ``get_agent_sessions_dir()``), i.e.
        exactly the split this fix is meant to remove.
        """
        return any(
            str(getattr(request, field, None) or "").strip()
            for field in cls._TENANT_TRIPLE_FIELDS
        )

    def _resolve_tenant_sessions_root(self, request: Any | None = None) -> Path | None:
        """Resolve the tenant sessions root that this request actually writes to.

        Precedence mirrors the other in-file facts sources so a tool-side
        ``chat.file`` history write lands in the same tree as the rest of the
        turn's events:

        1. ``resolve_tenant_sessions_dir(...)`` off the request's tenant triple —
           the same authoritative resolver the team stream uses (see
           ``process_team_message_stream``). This is the only branch that follows
           team/project workspaces, which are resolved per request rather than
           per adapter instance. **Only used when the request actually carries a
           tenant triple** (see :meth:`_request_carries_tenant_triple`); a request
           with no scope must not be resolved to the ``default`` tenant.
        2. ``_user_workspace_dir`` (adapter instance tenant root), matching the
           facade's ``_sessions_dir`` derivation for tenant-pool-owned managers.
        3. ``Path(self._workspace_dir).parent / "sessions"`` — the in-file
           convention for prewarm/standalone callers that have no bound paths.

        Returns ``None`` when nothing is resolvable; callers then fall back to
        ``get_agent_sessions_dir()``, which honours the bound agent root, so the
        record still lands with the rest of the turn. Returning ``None`` is never
        treated as "default tenant".
        """
        if request is not None and self._request_carries_tenant_triple(request):
            try:
                from jiuwenswarm.server.runtime.tenant_agent_pool import (
                    TenantAgentPool,
                )

                agent_id, service_id, workspace_key = TenantAgentPool.extract_ids(
                    request
                )
                return resolve_tenant_sessions_dir(
                    workspace_key,
                    service_id=service_id,
                    agent_id=agent_id,
                )
            except Exception:  # noqa: BLE001 - never break request binding
                logger.debug(
                    "[JiuWenSwarmDeepAdapter] resolve tenant sessions root from request failed",
                    exc_info=True,
                )
        user_ws = getattr(self, "_user_workspace_dir", None)
        if user_ws:
            try:
                return Path(user_ws) / get_agent_sessions_relative_dir()
            except Exception:  # noqa: BLE001 - never break request binding
                logger.debug(
                    "[JiuWenSwarmDeepAdapter] resolve tenant sessions root from workspace failed",
                    exc_info=True,
                )
        workspace_dir = getattr(self, "_workspace_dir", None)
        if workspace_dir:
            try:
                return Path(workspace_dir).parent / "sessions"
            except Exception:  # noqa: BLE001 - never break request binding
                logger.debug(
                    "[JiuWenSwarmDeepAdapter] resolve tenant sessions root from _workspace_dir failed",
                    exc_info=True,
                )
        return None

    def _bind_runtime_cron_context(
        self,
        *,
        channel_id: str | None,
        session_id: str | None,
        metadata: dict[str, Any] | None,
        request_id: str | None,
        mode: str | None,
        workspace_dir: str | None = None,
        project_dir: str | None = None,
        params: dict[str, Any] | None = None,
        request: Any | None = None,
    ) -> _RuntimeCronContextTokens:
        from openjiuwen.core.sys_operation.shell_process_registry import (
            set_shell_session_id,
        )
        from jiuwenswarm.common.request_identity import (
            apply_routing_metadata,
            web_routing_identity,
        )
        from jiuwenswarm.gateway.cron.enterprise_gate import extract_routing_triple

        normalized_channel = str(channel_id or "").strip() or CronTargetChannel.WEB.value
        normalized_mode = str(mode).strip() if isinstance(mode, str) and mode.strip() else None
        normalized_metadata = dict(metadata) if isinstance(metadata, dict) else None
        if normalized_metadata is None:
            normalized_metadata = {}
        if isinstance(request_id, str) and request_id.strip():
            normalized_metadata["request_id"] = request_id.strip()
        # 权威：顶层 user_id + metadata.routing；params 仅作本地 cron 已 merge 的补充。
        g, b, u = extract_routing_triple(normalized_metadata, params)
        routing = web_routing_identity(normalized_metadata)
        if g:
            routing["group_id"] = g
        if b:
            routing["bot_id"] = b
        if u:
            routing["user_id"] = u
        normalized_metadata = apply_routing_metadata(normalized_metadata, routing)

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

        channel_token = _CRON_TOOL_CHANNEL_ID.set(normalized_channel)
        session_token = _CRON_TOOL_SESSION_ID.set(session_id)
        metadata_token = _CRON_TOOL_METADATA.set(normalized_metadata)
        mode_token = _CRON_TOOL_MODE.set(normalized_mode)
        bound_token = _CRON_TOOL_BOUND.set(True)
        resource_id = str(routing.get("bot_id") or "").strip()
        policy_id = ""
        enterprise_config = getattr(self, "_enterprise_config", None)
        if (
            enterprise_config is not None
            and str(getattr(enterprise_config, "resource_id", "") or "").strip()
            == resource_id
        ):
            policy_refs = getattr(enterprise_config, "template_ref", {}).get(
                "a2a_access_policy", []
            )
            if isinstance(policy_refs, list) and len(policy_refs) == 1:
                policy_id = str(policy_refs[0] or "").strip()
        resource_token = _RUNTIME_TOOL_RESOURCE_ID.set(resource_id)
        policy_token = _RUNTIME_TOOL_A2A_POLICY_ID.set(policy_id)
        shell_token = set_shell_session_id(session_id)

        # 绑定 send_file 专用路由 ContextVar（与 skill_turbo / test 仓对齐）。
        # 默认值为 None，不会像 _CRON_TOOL_CHANNEL_ID 那样在 reset 后回落成 web。
        send_file_token: Token | None = None
        try:
            from jiuwenswarm.agents.harness.common.tools.send_file_to_user import (
                set_send_file_request_context,
            )

            # 原生交互模式下回合任务不继承请求任务的上下文：路由同时写进回合实际
            # 读取的运行时 session，回合收尾的系统直发从那里回读。
            send_file_token = set_send_file_request_context(
                request_id=(
                    request_id.strip()
                    if isinstance(request_id, str) and request_id.strip()
                    else None
                ),
                session_id=session_id,
                channel_id=normalized_channel,
                metadata=normalized_metadata,
                session=getattr(getattr(self, "_instance", None), "_interaction_session", None),
                # 租户 sessions 根目录随路由一起下发：chat.file 历史记录必须落在
                # 真实租户下（如 agent_office）。缺失时 append_history_record 会
                # 回退进程默认租户（agent_default），history.get 按真实会话目录
                # 查询读不到该记录，刷新后文件卡无法恢复。
                sessions_root=self._resolve_tenant_sessions_root(request),
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "[JiuWenSwarmDeepAdapter] set send_file request context failed: %s",
                exc,
            )

        # 回合级终态 rail 的请求级注入（S3 契约 §10.5 / §11.1 J1）：
        # request_id 作幂等键，params.is_supplement 标识补充说明轮 / 打字确认按续跑。
        turn_finalizer_token: Token | None = None
        try:
            from jiuwenswarm.agents.harness.common.rails.turn_finalizer_rail import (
                bind_turn_request,
            )

            raw_supplement = params.get("is_supplement") if isinstance(params, dict) else None
            turn_finalizer_token = bind_turn_request(
                request_id=(
                    request_id.strip()
                    if isinstance(request_id, str) and request_id.strip()
                    else None
                ),
                is_supplement=coerce_config_bool(raw_supplement, default=False)
                if raw_supplement is not None
                else None,
                # 同 send_file 路由：请求事实写进运行时 session，回合内才读得到。
                session=getattr(getattr(self, "_instance", None), "_interaction_session", None),
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "[JiuWenSwarmDeepAdapter] set turn finalizer request context failed: %s",
                exc,
            )

        scope = RuntimeScopeKey.from_adapter(self, session_id=session_id)
        request_workspace = workspace_dir or project_dir or normalized_metadata.get(
            "project_dir"
        )
        try:
            deepresearch_token = push_deepresearch_route(
                request_id=request_id or "",
                channel_id=normalized_channel,
                session_id=scope.session_id,
                service_id=scope.service_id,
                agent_id=scope.agent_id,
                workspace_key=scope.workspace_key,
                todo_tool_provider=lambda: self._get_todo_modify_tool(scope.session_id),
                todo_owner_required=self._deepresearch_requires_todo_owner,
                output_dir=self._deepresearch_artifact_output_dir(
                    normalized_metadata.get("project_dir")
                ),
            )
        except BaseException:
            _reset_runtime_cron_context(
                _RuntimeCronContextTokens(
                    channel=channel_token,
                    session=session_token,
                    metadata=metadata_token,
                    mode=mode_token,
                    bound=bound_token,
                    shell=shell_token,
                    deepresearch=None,
                    send_file=send_file_token,
                    resource_id=resource_token,
                    a2a_policy_id=policy_token,
                    turn_finalizer=turn_finalizer_token,
                ),
                suppress_errors=True,
            )
            raise
        return _RuntimeCronContextTokens(
            channel=channel_token,
            session=session_token,
            metadata=metadata_token,
            mode=mode_token,
            bound=bound_token,
            shell=shell_token,
            deepresearch=_DeepResearchRouteContextToken(deepresearch_token),
            send_file=send_file_token,
            resource_id=resource_token,
            a2a_policy_id=policy_token,
            turn_finalizer=turn_finalizer_token,
        )


    def _reset_stream_runtime_context(
        self,
        tokens: _RuntimeCronContextTokens,
        *,
        stream_consumer_cancelled: bool,
    ) -> None:
        """Always release DeepResearch routing without changing legacy cancel cleanup."""
        if stream_consumer_cancelled:
            _reset_deepresearch_route_context(tokens)
            return
        _reset_runtime_cron_context(tokens)

    async def _update_rails_for_mode(self, mode: str) -> None:
        """装配 agent 模式 rails。

        plan / fast 已合并为单一 ``agent`` 模式：统一挂载 plan 档能力
        （TaskPlanning / Subagent / 演进 rail 等），记忆固定为被动模式，
        不再按子模式分叉。历史 ``agent.plan`` / ``agent.fast`` 归一到此路径。
        """
        self._last_mode = mode
        await self._update_agent_rails()
        await self._sync_personal_context_rail(mode)

    def _personal_context_rail_enabled(self, mode: str) -> bool:
        """Return whether this request mode uses the embedded Core Rail."""

        supported_modes = (
            {"code", "code.normal", "code.plan"}
            if self._is_code_agent
            else {"agent", "agent.fast", "agent.plan"}
        )
        return mode in supported_modes and self._personal_context_runtime_enabled

    def set_personal_context_runtime_enabled(self, enabled: bool) -> None:
        """Store the Host switch snapshot for this adapter and future sessions."""

        self._personal_context_runtime_enabled = bool(enabled)
        if not self._is_session_scoped_adapter:
            for adapter in list(getattr(self, "_session_adapters", {}).values()):
                adapter.set_personal_context_runtime_enabled(enabled)

    async def refresh_personal_context_rail(self) -> None:
        """Apply the current Host switch to this adapter and live session adapters."""

        mode = self._last_mode
        if mode is not None:
            await self._sync_personal_context_rail(mode)
        if not self._is_session_scoped_adapter:
            for adapter in list(self._session_adapters.values()):
                cancelled: asyncio.CancelledError | None = None
                try:
                    await adapter.refresh_personal_context_rail()
                except asyncio.CancelledError as exc:
                    cancelled = exc
                except Exception as exc:  # noqa: BLE001
                    logger.warning(
                        "[JiuWenSwarmDeepAdapter] optional PersonalContext session "
                        "Rail refresh failed: %s",
                        type(exc).__name__,
                    )
                if cancelled is not None:
                    raise cancelled

    async def _sync_personal_context_rail(self, mode: str) -> None:
        """Register or detach the shared fixed-path Core Rail for work and code modes."""

        async with self._personal_context_rail_lock:
            enabled = self._personal_context_rail_enabled(mode)
            rail = self._personal_context_rail

            if rail is not None and not enabled:
                try:
                    await self._instance.unregister_rail(rail)
                except Exception as exc:  # noqa: BLE001
                    logger.warning(
                        "[JiuWenSwarmDeepAdapter] optional PersonalContext Rail "
                        "unregister failed: %s",
                        type(exc).__name__,
                    )
                    return
                self._personal_context_rail = None
                rail = None

            if not enabled:
                # Tools share the Rail lifecycle: detach them whenever the
                # feature turns off (teardown's "cleanup" mode lands here too).
                self._im_search_tools, self._im_search_tools_registered = (
                    self._sync_tool_group(
                        current_tools=self._im_search_tools,
                        registered=self._im_search_tools_registered,
                        enabled=False,
                        create_fn=list,
                        warn_label="im search tool",
                    )
                )
                return

            if rail is None:
                try:
                    rail = PersonalContextRail(
                        get_user_workspace_dir() / ".personal_context"
                    )
                    await self._instance.register_rail(rail)
                except Exception as exc:  # noqa: BLE001
                    if rail is not None:
                        try:
                            await self._instance.unregister_rail(rail)
                        except Exception as cleanup_exc:  # noqa: BLE001
                            logger.warning(
                                "[JiuWenSwarmDeepAdapter] optional PersonalContext Rail "
                                "registration cleanup failed: %s",
                                type(cleanup_exc).__name__,
                            )
                    self._personal_context_rail = None
                    logger.warning(
                        "[JiuWenSwarmDeepAdapter] optional PersonalContext Rail "
                        "registration failed: %s",
                        type(exc).__name__,
                    )
                    return
                self._personal_context_rail = rail
                logger.info(
                    "[JiuWenSwarmDeepAdapter] PersonalContextRail registered for %s", mode
                )

            # Mount the read-only im_search tool under the same switch so the
            # agent can retrieve learned IM history without being told to.
            # im_search 依赖 openjiuwen 的 personal_context.im；缺失时静默降级（不挂载）。
            _im_search_available = ImSearchTool is not None and SqliteImSearchStore is not None
            self._im_search_tools, self._im_search_tools_registered = (
                self._sync_tool_group(
                    current_tools=self._im_search_tools,
                    registered=self._im_search_tools_registered,
                    enabled=_im_search_available,
                    create_fn=lambda: (
                        [
                            ImSearchTool(
                                SqliteImSearchStore(
                                    get_user_workspace_dir() / ".personal_context"
                                ),
                                language=self._resolve_runtime_language(),
                            )
                        ]
                        if _im_search_available
                        else []
                    ),
                    warn_label="im search tool",
                )
            )

    async def _reconcile_evolution_rails(self) -> None:
        """Apply evolution rail configuration through its runtime owner."""
        if get_evolution_enabled(self._config_cache):
            await self._ensure_active_evolution_rails_registered_best_effort()
        elif (
            self._skill_evolution_rail is not None
            or self._evolution_interrupt_rail is not None
        ):
            await self._unconfigure_active_evolution_rails()

        ttse_wrap = {"react": {"ttse": self._resolved_ttse_config()}}
        if get_ttse_enabled(ttse_wrap):
            if self._ttse_rail is None:
                await self._ensure_ttse_rail_registered()
            else:
                self._sync_ttse_rail_config(self._config_cache)
        elif self._ttse_rail is not None:
            await self._unconfigure_ttse_rail()

        await self._reconcile_skill_sleep_rail()

    @staticmethod
    def _user_interaction_rail_attribute() -> str:
        return "_ask_user_rail"

    async def _set_user_interaction_enabled(self, enabled: bool) -> None:
        """Expose ``ask_user`` only when the requesting client can answer it."""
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

    async def _update_agent_rails(self) -> None:
        """agent 模式：注册 agent 专属 rails（原 plan 档能力并集）。"""
        if self._task_planning_rail is None:
            self._task_planning_rail = self._build_task_planning_rail()
            if self._task_planning_rail is not None:
                await self._instance.register_rail(self._task_planning_rail)
                logger.info("[JiuWenSwarmDeepAdapter] TaskPlanningRail registered for agent mode")
        if self._ask_user_rail is None:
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
        # 用户画像 rail（用户级记忆概览，mode-independent，有后台周期任务）
        await self._handle_office_ace_user_profile_rail_by_config()
        # 上下文 rail
        context_enabled = self._config_cache.get("context_engine_config", {}).get("enabled", False)

        if self._context_assemble_rail is None or self._context_assemble_mode != "agent":
            if self._context_assemble_rail is not None:
                await self._instance.unregister_rail(self._context_assemble_rail)
                self._context_assemble_rail = None
            disabled_list: list[str] = []
            try:
                # Prefer the already-built DisabledToolsRail (same source as
                # Progressive). Fall back to _config_cache, which IS the react
                # section (not config_base) — do not dig for a nested "react" key.
                rail_names = getattr(
                    self._disabled_tools_rail, "_disabled_tools", None
                )
                if rail_names:
                    disabled_list = [
                        str(name).strip()
                        for name in rail_names
                        if str(name).strip()
                    ]
                else:
                    disabled_list = resolve_string_or_list_config(
                        (self._config_cache or {}).get("disabled_tools")
                    )
            except Exception as exc:
                logger.warning(
                    "[JiuWenSwarmDeepAdapter] ignore malformed disabled_tools for "
                    "ContextAssembleRail: %s",
                    exc,
                )
            self._context_assemble_rail = _build_context_assemble_rail(
                disabled_tools=disabled_list or None,
                tool_name_allowlist=(
                    list(self._progressive_tool_rail.prompt_tool_allowlist())
                    if self._progressive_tool_rail is not None
                    else None
                ),
            )
            self._context_assemble_mode = "agent"
            if self._context_assemble_rail is not None:
                await self._instance.register_rail(self._context_assemble_rail)
                logger.info(
                    "[JiuWenSwarmDeepAdapter] ContextAssembleRail registered for agent mode "
                    "(disabled_tools=%s allowlist=%s)",
                    disabled_list,
                    list(self._progressive_tool_rail.prompt_tool_allowlist())
                    if self._progressive_tool_rail is not None
                    else None,
                )
            else:
                logger.warning(
                    "[JiuWenSwarmDeepAdapter] ContextAssembleRail build returned None; skip register"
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

        # Evolution runtime configure owns the complete regular + interrupt rail set.
        await self._reconcile_evolution_rails()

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

        # register_rail 会把后挂的 ContextAssemble / Memory 绑回沙箱，读盘再切本地。
        self._rebind_late_read_rails_to_local()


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
        if session_id is not None and session_id.startswith(("heartbeat", "cron", "diagnosis")):
            return
        if os.getenv("JIUWENCLAW_DISABLE_CRON_TOOLS") == "1":
            for existing in list(self._instance.ability_manager.list() or []):
                if getattr(existing, "name", "") in _CRON_TOOL_NAMES:
                    self._instance.ability_manager.remove(existing.name)
            self._cron_tools_registered_language = None
            logger.info(
                "[JiuWenSwarmDeepAdapter] skip cron tool registration: disabled by env"
            )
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

    async def _update_session_tools(
        self,
        session_id: str | None,
        request_id: str | None,
        channel_id: str | None = None,
    ) -> None:
        """刷新每请求相关的 cron / send_file 工具运行时状态。

        cron 工具实例只建一次（见 ``_ensure_cron_tools_registered``）。
        send_file 对齐 test/jiuwenclaw：每次请求卸载旧工具并重建 toolkit，
        避免单例 ``update_runtime_context`` 被并发请求覆盖实例字段。
        """
        self._ensure_cron_tools_registered(session_id)

        # send_file 工具：由 channels.<channel>.send_file_allowed 控制。
        # channel_id/metadata 由调用前的 _bind_runtime_cron_context 已写入 contextvar
        # （含专用 send_file_request_context）。
        config_base = get_config()
        channel = (
            str(channel_id or self._resolve_prompt_channel(session_id) or "web").strip() or "web"
        )
        send_file_enabled = (
            config_base.get("channels", {}).get(channel, {}).get("send_file_allowed")
        )
        # web 默认 True；officeclaw 与 test 仓对齐默认允许；其它 channel 默认 False
        if send_file_enabled is None:
            send_file_enabled = channel in {"web", "officeclaw"}
        agent_runtime_env = is_enterprise()
        if agent_runtime_env:
            send_file_enabled = True
            if self._enterprise_config is not None:
                enterprise_allowed = getattr(
                    self._enterprise_config, "send_file_allowed", None
                )
                if enterprise_allowed is not None:
                    send_file_enabled = bool(enterprise_allowed)
                else:
                    agent_policy = getattr(
                        self._enterprise_config, "agent_policy", None
                    )
                    if isinstance(agent_policy, dict) and "send_file_allowed" in agent_policy:
                        send_file_enabled = bool(agent_policy["send_file_allowed"])
        if send_file_enabled and request_id and session_id:
            channel_for_tool = _CRON_TOOL_CHANNEL_ID.get()
            metadata_for_tool = _CRON_TOOL_METADATA.get()
            # 先卸载上一次请求遗留的 send_file 工具，再按本请求重建。
            for existing in list(self._instance.ability_manager.list() or []):
                if getattr(existing, "name", "").startswith("send_file_to_user"):
                    remove_ability = getattr(
                        self._instance.ability_manager, "remove_ability", None
                    )
                    if callable(remove_ability):
                        remove_ability(existing.name)
                    else:
                        self._instance.ability_manager.remove(existing.name)
            self._send_file_toolkit = SendFileToolkit(
                request_id=request_id,
                session_id=session_id,
                channel_id=channel_for_tool,
                metadata=metadata_for_tool,
            )
            for sf_tool in self._send_file_toolkit.get_tools(tool_id="send_file_to_user"):
                self._register_agent_owned_tool(sf_tool, self._tool_owner_id())
                self._instance.ability_manager.add(sf_tool.card)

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

        fs_enabled, terminal_enabled = _acp_runtime_tools_enabled(request_metadata)
        has_runtime_capability = fs_enabled or terminal_enabled
        can_register_acp_runtime_tools = _should_register_acp_runtime_tools(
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
            acp_runtime_names = _select_registered_runtime_tool_names(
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
        # 远端工作区：agent 的 cwd/workspace 就是沙箱机器上的远端路径（如
        # /workspace）。该路径在宿主机上不存在，不能走下面的 os.path.isdir 校验，
        # 直接信任注入。remote=True 打标：本地执行类工具（宿主 Popen，如
        # mcp_exec_command）据此拒绝"拿沙箱路径在宿主机执行"——Linux 宿主上
        # 若恰有同名目录会静默写穿宿主文件系统（跨文件系统写穿）。
        remote_ws = self._remote_sandbox_workspace()
        if remote_ws:
            init_cwd(
                remote_ws,
                project_root=remote_ws,
                workspace=remote_ws,
                remote=True,
            )
            return
        workspace_root = str(
            collapse_nested_agent_workspace_dir(
                workspace or self._workspace_dir or self._project_dir or os.getcwd()
            )
        )
        runtime_cwd = str(cwd or "").strip()
        if not runtime_cwd or not os.path.isdir(runtime_cwd):
            runtime_cwd = str(self._project_dir or "").strip()
        if not runtime_cwd or not os.path.isdir(runtime_cwd):
            runtime_cwd = workspace_root
        runtime_cwd = str(collapse_nested_agent_workspace_dir(runtime_cwd))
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
        eternal_conversation_enabled: bool = False
        interaction_resume: bool = False
        interactive_ask: bool = False
        request_system_prompt: str | None = None
        # 用户上传附件（request.params["files"]）：注入 metadata 供 skill_turbo
        # 工具复制到 inputs["files"]，流水线 intent_classify 据此设 has_documents。
        files: Any = None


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

        from jiuwenswarm.common.path_provider import (
            bind_path_session_id,
            reset_path_session_id,
        )

        stage_timer = StageTimer()
        path_session_token = bind_path_session_id(runtime_config.session_id)
        try:
            await self._apply_runtime_config_stages(
                runtime_config,
                stage_timer,
                bind_request=bind_request,
            )
        finally:
            reset_path_session_id(path_session_token)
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
        # Request tenant bindings do not survive the supervisor round task.
        # Carry only the trusted session path, never cached authorization data.
        from jiuwenswarm.common.utils import get_agent_sessions_dir

        sessions_root = get_agent_sessions_dir()
        for rail_name in ("_skill_active_state_rail", "_skill_authorization_rail"):
            rail = getattr(self, rail_name, None)
            if rail is not None:
                rail.set_sessions_root(sessions_root)

        task_workspace = (
            runtime_config.workspace
            or runtime_config.project_dir
            or self._project_dir
            or str(get_default_project_session_workspace_dir(runtime_config.session_id))
        )
        host_workspace_root = task_workspace
        host_cwd = runtime_config.cwd or host_workspace_root
        # 远端工作区（脑手分离）：agent 的 cwd / workspace 是沙箱机器上的远端路径
        # （后端声明的工作区，如 /workspace）。policy 不写 bind_mounts——
        # host_path 由后端创建载体时确定，不生成远端目录。
        remote_ws = self._remote_sandbox_workspace()
        if remote_ws:
            agent_cwd = remote_ws
            agent_workspace = remote_ws
        else:
            agent_cwd = host_cwd
            agent_workspace = host_workspace_root
            await self._reconcile_sandbox_for_workspace(host_workspace_root)
        self._seed_runtime_cwd(agent_cwd, workspace=agent_workspace)
        # Persist paths on StreamEventRail so the interaction round task can
        # rebind openjiuwen CwdState (request-task init_cwd does not propagate).
        if self._stream_event_rail is not None:
            self._stream_event_rail.set_runtime_cwd_paths(
                cwd=agent_cwd,
                project_root=(
                    # 远端模式下 project_root 必须同为远端路径：混挂宿主
                    # project_dir 会造成 remote cwd + host project_root 的
                    # 撕裂态（评审 #205588030）。
                    remote_ws
                    if remote_ws
                    else (
                        runtime_config.project_dir
                        or self._project_dir
                        or host_workspace_root
                    )
                ),
                workspace=agent_workspace,
                # remote 标记随路径持久化：轮任务重绑 init_cwd 时透传，
                # 否则本地执行类工具的远端拒绝守卫在工具上下文失效。
                remote=bool(remote_ws),
            )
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

        circuit_breaker_rail = getattr(self, "_circuit_breaker_rail", None)
        if circuit_breaker_rail is not None:
            circuit_breaker_rail.set_language(resolved_language)
        for rail_name in ("_stalled_access_circuit_rail", "_last_iteration_finalize_rail"):
            localized_rail = getattr(self, rail_name, None)
            if localized_rail is not None:
                localized_rail.set_language(resolved_language)

        eternal_conversation_rail = getattr(self, "_eternal_conversation_rail", None)
        if eternal_conversation_rail is not None:
            self._eternal_conversation_enabled = runtime_config.eternal_conversation_enabled
            eternal_conversation_rail.configure_runtime(
                enabled=runtime_config.eternal_conversation_enabled,
                session_id=runtime_config.session_id,
                request_id=runtime_config.request_id,
                mode=runtime_config.mode,
                channel=resolved_channel,
                project_dir=runtime_config.project_dir or self._project_dir,
                model=getattr(self, "_active_request_model", None) or self._model,
                interaction_resume=runtime_config.interaction_resume,
            )
            if (
                self._eternal_conversation_enabled
                and self._context_processor_rail is not None
                and self.shutdown_context_session_memory(self._context_processor_rail)
            ):
                logger.info(
                    "[JiuWenSwarmDeepAdapter] SessionMemoryManager disabled: "
                    "eternal conversation owns semantic memory"
                )
        stage_timer.mark("eternal_conversation")

        if self._runtime_prompt_rail:
            self._runtime_prompt_rail.set_language(resolved_language)
            self._runtime_prompt_rail.set_channel(resolved_channel)
            self._runtime_prompt_rail.set_trusted_dirs(
                runtime_config.trusted_dirs if bind_request else None
            )
            self._runtime_prompt_rail.set_remote_workspace(remote_ws)
            self._runtime_prompt_rail.set_runtime_paths(
                cwd=agent_cwd,
                project_dir=runtime_config.project_dir or self._project_dir,
                workspace_dir=self._workspace_dir,
            )
            self._runtime_prompt_rail.set_execution_paths(
                cwd=agent_cwd,
                project_root=(
                    # 远端模式下同为远端路径，理由同 StreamEventRail 侧。
                    remote_ws if remote_ws else host_workspace_root
                ),
                workspace=agent_workspace,
                remote=bool(remote_ws),
            )
            self._runtime_prompt_rail.set_model_name(self._resolve_model_name())
            self._runtime_prompt_rail.set_mode(runtime_config.mode)
            self._runtime_prompt_rail.set_session_id(runtime_config.session_id)
            self._runtime_prompt_rail.set_request_system_prompt(
                runtime_config.request_system_prompt if bind_request else None
            )
        if self._response_prompt_rail:
            self._response_prompt_rail.set_channel(resolved_channel)
            metadata = runtime_config.request_metadata if bind_request else None
            self._response_prompt_rail.set_skip_a2ui(
                isinstance(metadata, dict) and metadata.get("skip_a2ui") is True
            )
        # PermissionInterruptRail: per-request trusted_dirs 注入，使 external_directory
        # 检查将这些子树视为 internal 而跳过 ask/deny（与 RuntimePromptRail 对齐）。
        # 用 getattr 兼容绕过 __init__ 的测试构造（_permission_rail 仅在 rail 构建流程赋值）。
        permission_rail = getattr(self, "_permission_rail", None)
        if permission_rail is not None and bind_request:
            try:
                self._sync_permission_workspace(permission_rail)
                permission_rail.set_trusted_dirs(runtime_config.trusted_dirs)
            except Exception:
                logger.debug(
                    "[JiuWenSwarmDeepAdapter] permission_rail.set_trusted_dirs failed",
                    exc_info=True,
                )
        stage_timer.mark("rail_setters")

        self._schedule_runtime_state_write(
            mode=runtime_config.mode,
            language=resolved_language,
            channel=resolved_channel,
            session_id=runtime_config.session_id,
            project_dir=runtime_config.project_dir
            or agent_cwd
            or self._project_dir
            or str(get_default_project_session_workspace_dir(runtime_config.session_id)),
        )
        stage_timer.mark("runtime_state")

        await self._update_rails_for_mode(runtime_config.mode)
        stage_timer.mark("rails_for_mode")

        await self._set_user_interaction_enabled(runtime_config.supports_user_interaction)
        stage_timer.mark("user_interaction")

        await self._update_tools_for_mode(
            runtime_config.mode, runtime_config.session_id, runtime_config.request_id
        )
        stage_timer.mark("tools_for_mode")

        await self._update_session_tools(
            runtime_config.session_id,
            runtime_config.request_id,
            channel_id=runtime_config.channel_id,
        )
        stage_timer.mark("session_tools")

        if bind_request:
            self._refresh_acp_runtime_tools(
                runtime_config.session_id,
                runtime_config.request_id,
                runtime_config.channel_id,
                runtime_config.request_metadata,
            )
            # 注入 request_id / channel_id / session_id，供 skill_turbo 等工具从 metadata 直接读取
            try:
                from jiuwenswarm.server.runtime.skill_turbo.skill_turbo_tools import (
                    set_current_request_metadata,
                )
                meta = dict(runtime_config.request_metadata or {})
                # request_id / channel_id 用 runtime_config 权威值兜底（来源 request.request_id /
                # request.channel_id）。wire metadata 缺失这两个字段时（officeclaw 常见），
                # skill_turbo 的 _load_jw_send_file 会因 ctx.request_id/channel_id 为空而注册不了
                # send_file_to_user，导致 PPT 等 skill 产物无法自动发送。
                meta.setdefault("request_id", runtime_config.request_id or "")
                meta.setdefault("channel_id", runtime_config.channel_id or "")
                meta.setdefault("session_id", runtime_config.session_id)
                # 宿主project_dir是本次请求显式工作区；在工具跨任务转绑前统一输出字段。
                output_dir = meta.get("output_dir")
                request_project_dir = runtime_config.project_dir
                output_missing = output_dir is None or isinstance(output_dir, str) and not output_dir.strip()
                if output_missing and isinstance(request_project_dir, str):
                    request_project_dir = request_project_dir.strip()
                    if request_project_dir and Path(request_project_dir).is_absolute():
                        meta["output_dir"] = request_project_dir
                # language：skill_turbo 停止提示按语言切换的词源（与
                # _resolve_prompt_language 同一配置，归一化 cn/en）。
                # wire metadata 不携带该键，须显式补齐。
                meta.setdefault("language", self._resolve_runtime_language())
                # effective_project_dir：优先 metadata 的 effective_project_dir，回退 agent_workspace。
                # 与 effective_request_workspace_dir ContextVar 对齐，随 metadata 副本转绑到工具执行上下文。
                md_epd = (
                    meta.get("effective_project_dir")
                    if isinstance(meta.get("effective_project_dir"), str)
                    else None
                )
                meta["effective_project_dir"] = (
                    md_epd.strip() if md_epd and md_epd.strip() else agent_workspace
                )
                # interactive_ask：引导模式显式 opt-in。不得回退 supports_user_interaction
                # （OfficeClaw 会话 HITL 能力恒为 True，否则未点引导模式也会走大纲审阅）。
                meta["interactive_ask"] = bool(runtime_config.interactive_ask)
                # 用户上传附件注入 metadata：skill_turbo 工具构建 inputs 时从此读取，
                # 复制到 inputs["files"] 供流水线 intent_classify 检测文档路径（has_documents 门控）。
                if runtime_config.files is not None:
                    meta["files"] = runtime_config.files
                set_current_request_metadata(meta)
                # Align with test/jiuwenclaw: also bind effective workspace ContextVar
                # in the request task (skill_turbo / fork readers). Tool CwdState is
                # rebound separately via StreamEventRail.set_runtime_cwd_paths.
                try:
                    from jiuwenswarm.agents.harness.common.tools.subagent_executor.context_vars import (
                        set_effective_request_workspace_dir,
                    )

                    set_effective_request_workspace_dir(meta["effective_project_dir"])
                except Exception:
                    logger.debug(
                        "[AgentServer] set_effective_request_workspace_dir failed",
                        exc_info=True,
                    )
                # 同步副本到 StreamEventRail：工具在 harness 执行任务里运行，
                # 本任务设置的 ContextVar 不跨任务传播，rail 会在 before_tool_call
                # （工具执行上下文）重新绑定，否则 skill_turbo 的 HITL 断点会存到
                # 随机 UUID sid 下、恢复时无法命中（fallback DeepAgent 全量重跑）。
                if self._stream_event_rail is not None:
                    self._stream_event_rail.set_skill_turbo_request_metadata(meta)
                # 同步副本到 TaskExecutionRail：其 priority(85) 高于
                # StreamEventRail(80)，before_tool_call 先于 ContextVar 重绑
                # 执行，产物基线懒建需直接从副本解析请求级工作区
                if self._task_execution_rail is not None:
                    self._task_execution_rail.set_skill_turbo_request_metadata(meta)
            except Exception:
                logger.warning(
                    "[AgentServer] bind request metadata for skill_turbo failed: "
                    "session_id=%s",
                    runtime_config.session_id,
                    exc_info=True,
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
            # 非群聊数字分身且记忆启用时，恢复写入工具
            else:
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


    async def start_interaction(self, session_id: str) -> None:
        """Bind a product Session and start this adapter's DeepAgent interaction loop.

        Public entry for the facade/session-pool path. A missing instance or
        failed readiness check propagates so the warm pool cannot publish a
        partially initialized slot.
        """
        if self._instance is None:
            raise RuntimeError("DeepAgent instance is not initialized")
        from openjiuwen.core.session.agent import create_agent_session

        session = create_agent_session(
            session_id=session_id,
            card=getattr(self._instance, "card", None),
        )
        await session.pre_run(inputs={})
        # Bind env overlay and session id so the DeepAgent supervisor task
        # (created by start() via asyncio.create_task) copies them. One
        # supervisor serves one session, so this value is not updated later.
        from jiuwenswarm.common.log_context import bind_log_session, unbind_log_session

        log_bind = bind_log_session(session_id)
        ns_token, overlay_token, wk_token = self._bind_request_env_overlay()
        try:
            await self._instance.start(session=session)
            logger.info(
                "[JiuWenSwarmDeepAdapter] start completed: session_id=%s",
                session_id,
            )
        finally:
            self._reset_request_env_bindings(ns_token, overlay_token, wk_token)
            unbind_log_session(*log_bind)
        if getattr(self._instance, "_interaction_started", True) is not True:
            raise RuntimeError(f"DeepAgent interaction did not become ready: {session_id}")

    async def prepare_session(
        self,
        *,
        session_id: str,
        channel_id: str,
        mode: str,
        project_dir: str | None = None,
        request: AgentRequest | None = None,
    ) -> None:
        """Create a session child and apply stable runtime state without input."""
        # 只有 session.prepare 带 request：它新建的实例超过 PREPARED_SESSION_UNUSED_TTL_SEC 没被对话取用就回收。
        sid = _session_adapter_key(session_id)
        track_unused = (
            request is not None
            and not self._is_session_scoped_adapter
            and sid not in self._session_adapters
        )
        adapter = await self._get_or_create_session_adapter(session_id, request=request)
        # 对话先到并已取走该会话：不再配置，免得覆盖它那一轮的运行时状态。
        if request is not None and not session_prepare_tracker.is_built(sid):
            return
        # 建好即登记、不等 configure：其间被取用会经取用路径撤销登记并记命中结果。
        if track_unused and self._session_adapters.get(sid) is adapter:
            self._mark_prepared_session_unused(sid)
        await adapter.configure_session_runtime(
            session_id=session_id,
            channel_id=channel_id,
            mode=mode,
            project_dir=project_dir,
        )


    def _read_session_interrupt_state(self) -> Any:
        """当前交互会话里的工具暂停。没有则返回 None。"""
        instance = getattr(self, "_instance", None)
        if instance is None:
            return None
        sessions = (
            getattr(instance, "_interaction_session", None),
            getattr(instance, "_loop_session", None),
        )
        seen: list[Any] = []
        for session in sessions:
            if session is None or any(session is item for item in seen):
                continue
            seen.append(session)
            targets = (session, getattr(session, "_inner", None))
            for target in targets:
                if target is None:
                    continue
                getter = getattr(target, "get_state", None)
                if not callable(getter):
                    continue
                try:
                    state = getter(INTERRUPTION_KEY)
                except Exception:  # noqa: BLE001
                    continue
                if state is not None:
                    return state
        return None

    async def _reload_cron_interrupt(self, cron_inner: Any, session_id: str, request_id: str) -> None:
        """审批续跑时，从执行落盘的 checkpointer 把暂停中的工具调用读回来。"""
        if self._read_session_interrupt_state() is not None:
            return
        candidates: list[Any] = []
        primary = _cron_execution_checkpointer(cron_inner)
        adapter_cp = self._get_adapter_checkpointer()
        factory_cp = CheckpointerFactory.get_checkpointer()
        for candidate in (primary, adapter_cp, factory_cp):
            if candidate is None or any(candidate is item for item in candidates):
                continue
            candidates.append(candidate)
        for checkpointer in candidates:
            try:
                await checkpointer.pre_agent_execute(cron_inner, None)
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "[CRON-CTX] cron interrupt reload failed: session_id=%s "
                    "error=%s request_id=%s",
                    session_id, exc, request_id,
                )
                continue
            if self._read_session_interrupt_state() is not None:
                logger.info(
                    "[CRON-CTX] cron interrupt reloaded: session_id=%s request_id=%s",
                    session_id, request_id,
                )
                return

    async def _recover_cron_session_context(
        self,
        session_id: str,
        request_id: str,
        *,
        reload_interrupt: bool = False,
    ) -> None:
        """cron_* 续聊 / 审批续跑：从执行时写入的 checkpointer 恢复，空上下文再回灌一次历史。"""
        if not str(session_id).startswith("cron_") or self._instance is None:
            return
        cron_session = getattr(self._instance, "_interaction_session", None)
        cron_inner = getattr(cron_session, "_inner", None) if cron_session is not None else None
        if cron_inner is None:
            return
        if not _cron_session_has_context(cron_inner):
            try:
                self._validate_checkpointer_consistency(
                    self._get_adapter_checkpointer(),
                    _cron_execution_checkpointer(cron_inner),
                )
                await _cron_execution_checkpointer(cron_inner).pre_agent_execute(
                    cron_inner, None
                )
                logger.info(
                    "[CRON-CTX] cron session re-recover: session_id=%s request_id=%s",
                    session_id, request_id,
                )
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "[CRON-CTX] cron session re-recover failed: session_id=%s "
                    "error=%s request_id=%s",
                    session_id, exc, request_id,
                )
        if reload_interrupt:
            await self._reload_cron_interrupt(cron_inner, session_id, request_id)
        if _cron_session_has_context(cron_inner):
            return
        await self._rehydrate_empty_cron_context(session_id, request_id)

    _STALE_CRON_PERMISSION_TEXT = (
        "这次审批没有对上暂停中的命令，已停止，避免重新生成另一条命令。"
        "请重新执行该定时任务。"
    )

    async def _block_stale_cron_permission_resume(self, request: Any) -> bool:
        """cron_* 审批续跑：恢复后仍无 paused tool 则硬拦，避免误开新一轮工具。

        返回 True 表示调用方应拒绝本次 resume，并向用户展示
        ``_STALE_CRON_PERMISSION_TEXT``。
        """
        session_id = str(getattr(request, "session_id", "") or "")
        params = request.params if isinstance(getattr(request, "params", None), dict) else {}
        reload_interrupt = (
            session_id.startswith("cron_")
            and str(params.get("source") or "") == "permission_interrupt"
        )
        if not reload_interrupt:
            return False
        await self._recover_cron_session_context(
            session_id,
            str(getattr(request, "request_id", "") or ""),
            reload_interrupt=True,
        )
        if self._read_session_interrupt_state() is not None:
            return False
        logger.warning(
            "[CRON-CTX] blocking stale cron permission resume (no paused tool): "
            "session_id=%s bound_session_id=%s request_id=%s",
            session_id,
            self._bound_interaction_session_id(),
            getattr(request, "request_id", ""),
        )
        return True

    def _bound_interaction_session_id(self) -> str:
        session = getattr(getattr(self, "_instance", None), "_interaction_session", None)
        if session is None:
            return ""
        for target in (session, getattr(session, "_inner", None)):
            if target is None:
                continue
            sid_attr = getattr(target, "session_id", None)
            if callable(sid_attr):
                try:
                    sid = str(sid_attr() or "").strip()
                except Exception:  # noqa: BLE001
                    continue
                if sid:
                    return sid
            elif isinstance(sid_attr, str) and sid_attr.strip():
                return sid_attr.strip()
        return ""

    async def _commit_hitl_pause_before_card(self, session_id: str, request_id: str) -> None:
        """审批卡发出前先把暂停状态落盘，保证恢复请求能读到本轮上下文。"""
        if self._instance is None:
            return
        session = getattr(self._instance, "_interaction_session", None)
        if session is None:
            return
        react_agent = getattr(self._instance, "react_agent", None)
        context_engine = getattr(react_agent, "context_engine", None) if react_agent is not None else None
        committed = False
        msg_count = 0
        if context_engine is not None:
            try:
                ctx = context_engine.get_context(session_id=session_id)
                msg_count = len(list(ctx.get_messages() or [])) if ctx is not None else 0
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "[HITL-CTX] context probe before permission card failed: "
                    "session_id=%s request_id=%s error=%s",
                    session_id, request_id, exc,
                )
                ctx = None
                msg_count = 0
            if ctx is None or msg_count <= 0:
                logger.info(
                    "[HITL-CTX] checkpoint skip: no persistable context: "
                    "session_id=%s request_id=%s msg_count=%s",
                    session_id, request_id, msg_count,
                )
            else:
                try:
                    await context_engine.save_contexts(session)
                except Exception as exc:  # noqa: BLE001
                    logger.warning(
                        "[HITL-CTX] save contexts before permission card failed: "
                        "session_id=%s request_id=%s error=%s",
                        session_id, request_id, exc,
                    )
                else:
                    try:
                        await session.commit()
                        committed = True
                    except Exception as exc:  # noqa: BLE001
                        logger.warning(
                            "[HITL-CTX] interrupt commit before permission card failed: "
                            "session_id=%s request_id=%s error=%s",
                            session_id, request_id, exc,
                        )
        try:
            self.mark_session_awaiting_tool_permission(session_id)
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "[HITL-CTX] mark awaiting permission failed: "
                "session_id=%s request_id=%s error=%s",
                session_id, request_id, exc,
            )
        if committed:
            logger.info(
                "[HITL-CTX] interrupt committed before permission card: "
                "session_id=%s request_id=%s msg_count=%s",
                session_id, request_id, msg_count,
            )

    async def _rehydrate_empty_cron_context(self, session_id: str, request_id: str) -> None:
        """仅 cron_*：checkpoint 仍空、内存 context 也没有消息时，用历史回灌一次。"""
        react_agent = getattr(self._instance, "react_agent", None)
        context_engine = getattr(react_agent, "context_engine", None) if react_agent is not None else None
        if context_engine is None:
            return
        ctx = context_engine.get_context(session_id=session_id)
        if ctx is not None:
            try:
                if list(ctx.get_messages() or []):
                    return
            except Exception:  # noqa: BLE001
                pass
            try:
                await context_engine.clear_context(session_id=session_id)
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "[CRON-CTX] clear empty cron context failed: session_id=%s error=%s",
                    session_id, exc,
                )
                return
        from jiuwenswarm.agents.harness.common.session_ops_service import (
            warmup_session_context,
        )

        await warmup_session_context(
            deep_agent=self._instance,
            session_id=session_id,
            history_before_request_id=request_id,
        )

    async def _persist_cron_checkpoint(self, session_id: str, request_id: str) -> None:
        """非流式 cron 执行收尾补 commit：把 context_engine 内存 context 落盘到 checkpointer。

        根因：cron 走非流式 ``_inner_invoke``，其 commit 挂在 ``need_cleanup`` 下；而 adapter 在
        ``start_interaction`` 已提前绑定 session，``invoke`` 收到现成 session 致 ``need_cleanup=False``，
        commit 被跳过，导致 ``cron_*`` 在 checkpointer 恒为空、web 恢复读不到历史。此处对齐流式路径
        （``_inner_stream`` 的 ``is_agent_session`` 分支会自动 commit），显式补一次落盘。
        姿势参照流式收尾：save_contexts 之后走 ``commit()``。
        ``post_run()`` 在 ``_post_run_done`` 后直接返回，cron 非流式收尾会把落盘跳掉。
        """
        try:
            if self._instance is None:
                return
            react_agent = getattr(self._instance, "react_agent", None)
            if react_agent is None:
                return
            context_engine = react_agent.context_engine
            # 无可落盘的 context 则跳过，避免写空状态。
            _ctx = context_engine.get_context(session_id=session_id)
            if _ctx is None:
                return
            try:
                _ctx_msg_count = len(list(_ctx.get_messages() or []))
            except Exception:  # noqa: BLE001
                _ctx_msg_count = 0
            if _ctx_msg_count <= 0:
                return
            # 用运行中的 _interaction_session（而非新建 session）：
            # save_contexts 内部 _save_state_to_session 会把 context messages 存回该 session 的
            # global_state['context']，commit 再落盘 checkpointer。跨 channel 的 web adapter
            # 复用本会话时会通过上方的 re-recover 从 checkpoint 读回这些 messages。
            session = getattr(self._instance, "_interaction_session", None)
            if session is None:
                logger.warning(
                    "[CRON-CTX] cron checkpoint skip: no active _interaction_session "
                    "session_id=%s request_id=%s",
                    session_id, request_id,
                )
                return
            await context_engine.save_contexts(session)
            # post_run 在 _post_run_done 后会直接返回，cron 非流式收尾必须走 commit。
            await session.commit()
            logger.info(
                "[CRON-CTX] cron checkpoint committed: session_id=%s request_id=%s "
                "msg_count=%s",
                session_id, request_id, _ctx_msg_count,
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "[CRON-CTX] cron checkpoint commit failed: session_id=%s "
                "request_id=%s error=%s",
                session_id, request_id, exc,
            )

    async def _persist_session_checkpoint(self, session_id: str, request_id: str) -> None:
        """流式 chat 收尾补 commit：把 context_engine 内存 context 落盘到 checkpointer。

        流式 chat.send 走``_inner_stream``，其 ``session.commit()`` 挂在 ``need_cleanup`` 分支下；
        而 adapter 在 ``start_interaction`` 已提前绑定 session，``_inner_stream`` 收到现成 session 致
        ``need_cleanup=False``，commit 被跳过。于是 ``context_engine`` 内存里本轮新增的对话
        （user/assistant/tool 消息）从未经 ``save_contexts`` 回写到 ``session.global_state['context']``，
        checkpointer 存的 context 停在恢复时的旧值。重启或跨 channel 后，
        下一轮 ``pre_agent_execute`` 从 checkpointer restore 出来的就只有 上轮残留的残缺状态，历史对话丢失，相当于全新会话。
        """
        try:
            if self._instance is None:
                return
            react_agent = getattr(self._instance, "react_agent", None)
            if react_agent is None:
                return
            context_engine = react_agent.context_engine
            # 无可落盘的 context 则跳过，避免写空状态覆盖既有历史。
            _ctx = context_engine.get_context(session_id=session_id)
            if _ctx is None:
                return
            try:
                _ctx_msg_count = len(list(_ctx.get_messages() or []))
            except Exception:  # noqa: BLE001
                _ctx_msg_count = 0
            if _ctx_msg_count <= 0:
                return
            # 用运行中的 _interaction_session（而非新建 session）：
            # save_contexts 内部 _save_state_to_session 会把 context messages 存回该 session 的
            # global_state['context']，commit 再触发 post_agent_execute → _agent_storage.save 落盘。
            # 下一轮 pre_agent_execute 即可从 checkpointer restore 回这些 messages。
            session = getattr(self._instance, "_interaction_session", None)
            if session is None:
                logger.warning(
                    "[STREAM-CTX] checkpoint skip: no active _interaction_session "
                    "session_id=%s request_id=%s",
                    session_id, request_id,
                )
                return
            await context_engine.save_contexts(session)
            await session.commit()  # → post_agent_execute → _agent_storage.save 落盘
            logger.info(
                "[STREAM-CTX] checkpoint committed: session_id=%s request_id=%s "
                "msg_count=%s",
                session_id, request_id, _ctx_msg_count,
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "[STREAM-CTX] checkpoint commit failed: session_id=%s "
                "request_id=%s error=%s",
                session_id, request_id, exc,
            )

    def _init_skill_turbo_tool(self) -> None:
        """Initialize skill_turbo tool for SkillTurbo integration."""
        if self._instance is None:
            return
        try:
            config_base = get_config()
            react_config = config_base.get("react", {}) if isinstance(config_base, dict) else {}
            skill_turbo_config = react_config.get("skill_turbo", {}) if isinstance(react_config, dict) else {}
            enabled = skill_turbo_config.get("enabled", False) if isinstance(skill_turbo_config, dict) else False
            if not enabled:
                logger.info("[JiuWenSwarmDeepAdapter] SkillTurbo disabled, skipping tool registration")
                return

            from jiuwenswarm.server.runtime.skill_turbo.skill_turbo_tools import get_skill_turbo_tools

            for tool in get_skill_turbo_tools():
                registered = self._register_shared_tool(tool)
                self._instance.ability_manager.add(registered.card)

            # 注入 adapter 到 StreamEventRail
            if self._stream_event_rail is not None:
                self._stream_event_rail.set_skill_turbo_adapter(self)
                if self._checkpointer is not None:
                    self._stream_event_rail.set_checkpointer(self._checkpointer)

            logger.info("[JiuWenSwarmDeepAdapter] skill_turbo tool initialized")
        except Exception as exc:
            logger.warning("[JiuWenSwarmDeepAdapter] Failed to initialize skill_turbo tool: %s", exc)


    @staticmethod
    def _build_skill_turbo_prompt_rail() -> Any | None:
        """构建 SkillTurboPromptRail: 注入 skill_acceleration_exec 使用指南。

        仅在 config.react.skill_turbo.enabled = true 时创建，否则返回 None。
        When ``skill_acceleration_exec`` is on ``react.disabled_tools``, the rail
        is still created but with ``acceleration_disabled=True`` so the guide
        section is never injected (explicit data flow; no sibling-rail scan).
        """
        try:
            config_base = get_config()
            react_config = config_base.get("react", {}) if isinstance(config_base, dict) else {}
            skill_turbo_config = react_config.get("skill_turbo", {}) if isinstance(react_config, dict) else {}
            enabled = skill_turbo_config.get("enabled", False) if isinstance(skill_turbo_config, dict) else False
            if not enabled:
                return None

            acceleration_disabled = False
            try:
                disabled_list = resolve_string_or_list_config(
                    react_config.get("disabled_tools") if isinstance(react_config, dict) else None
                )
                acceleration_disabled = "skill_acceleration_exec" in disabled_list
            except Exception as exc:
                logger.warning(
                    "[JiuWenSwarmDeepAdapter] ignore malformed disabled_tools for "
                    "SkillTurboPromptRail: %s",
                    exc,
                )

            from jiuwenswarm.server.runtime.skill_turbo.rails.accelerator_rail import SkillAcceleratorRail
            rail = SkillAcceleratorRail(acceleration_disabled=acceleration_disabled, config=skill_turbo_config)
            logger.info(
                "[JiuWenSwarmDeepAdapter] SkillTurboPromptRail create success "
                "(acceleration_disabled=%s)",
                acceleration_disabled,
            )
            return rail
        except Exception as exc:
            logger.warning("[JiuWenSwarmDeepAdapter] SkillTurboPromptRail create failed: %s", exc)
            return None

    @staticmethod
    def _build_skill_turbo_delivery_summary_rail() -> Any | None:
        """构建 SkillTurboDeliverySummaryRail: tool_result 后发出 PPT 交付总结。

        仅在 config.react.skill_turbo.enabled = true 时创建，否则返回 None。
        """
        try:
            config_base = get_config()
            react_config = config_base.get("react", {}) if isinstance(config_base, dict) else {}
            skill_turbo_config = react_config.get("skill_turbo", {}) if isinstance(react_config, dict) else {}
            enabled = skill_turbo_config.get("enabled", False) if isinstance(skill_turbo_config, dict) else False
            if not enabled:
                return None

            from jiuwenswarm.server.runtime.skill_turbo.rails.delivery_summary_rail import (
                SkillTurboDeliverySummaryRail,
            )

            rail = SkillTurboDeliverySummaryRail()
            logger.info(
                "[JiuWenSwarmDeepAdapter] SkillTurboDeliverySummaryRail create success"
            )
            return rail
        except Exception as exc:
            logger.warning(
                "[JiuWenSwarmDeepAdapter] SkillTurboDeliverySummaryRail create failed: %s",
                exc,
            )
            return None

    # ──────────── SkillTurbo 集成 ────────────

    def build_skill_turbo_config(self) -> dict[str, Any]:
        """构建 SkillTurbo 配置."""
        react_config = getattr(self, '_config_cache', {})
        execution_config = react_config.get('skill_turbo', {}) if isinstance(react_config, dict) else {}
        ability_manager = getattr(self._instance, "ability_manager", None)
        tool_cards = ability_manager.list() if ability_manager is not None else []

        fallback_handler = self._create_skill_turbo_fallback_handler()

        cfg: dict[str, Any] = {
            'skill_turbo': copy.deepcopy(execution_config),
            # skill_codes_dir 不再传入：外部 turbo 走
            # resolve_agent_registered_skill_dirs 标准链路发现（见
            # SkillTurboEnvironment._scan_external_turbo_skills）；
            # 此前误传模块路径字符串（非文件系统路径），已移除。
            "tool_cards": tool_cards,
            "lookup_tool_card": getattr(ability_manager, "get", None),
            "model_client": self._model,
            "fallback_handler": fallback_handler,
            "card": self._instance.card if self._instance is not None else None,
            "llm_concurrency_limit": 20,
            "vision_model_config": self._vision_model_config,
            "audio_model_config": self._audio_model_config,
            "video_model_enabled": bool(self._video_model_config),
            "image_gen_enabled": bool(self._image_gen_model_config),
            "sys_operation": self._sys_operation,
        }
        body = getattr(self, "_agent_permissions_body", None)
        if isinstance(body, dict):
            cfg["permissions"] = copy.deepcopy(body)
            persist_target = getattr(self, "_permissions_persist_agent_id", None)
            if persist_target:
                cfg["permissions_persist_target_agent_id"] = str(persist_target)
        return cfg

    def _create_skill_turbo_fallback_handler(self) -> Any:
        """创建 SkillTurbo 节点级 fallback handler。"""
        from jiuwenswarm.server.runtime.skill_turbo.fallback_handler import DeepAgentFallbackHandler

        return DeepAgentFallbackHandler(
            adapter=self,
            request_id="",
            channel_id="",
            session_id="",
        )

    async def spawn_fallback(
        self,
        query: str,
        parent_session: Any | None = None,
    ) -> str:
        """执行 SkillTurbo fallback：以隔离 subagent 跑一次任务，返回子代理输出文本。

        复用 openjiuwen 原生 ``create_subagent("general-purpose", ...)``（继承父 agent
        工具与 SysOperationRail），经 ``invoke_subagent_with_trace`` 阻塞执行。
        fallback 子代理临时禁用权限审批 rail（spawn 结束后恢复共享实例状态），
        避免工具调用中断等待审批导致输出为空。
        抛异常表示子代理执行失败——含以未解决的 HITL interrupt 结束的场景
        （interrupt result 无 output，归入失败显式报错而非吞成空输出）；
        返回字符串表示已跑完（是否达成节点契约由 handler 判定）。
        """
        from jiuwenswarm.server.runtime.debug_trace import invoke_subagent_with_trace

        parent_session_id = ""
        if parent_session is not None and hasattr(parent_session, "get_session_id"):
            parent_session_id = str(parent_session.get_session_id() or "")
        sub_session_id = (
            f"{parent_session_id or 'skill_turbo'}_skill_turbo_fallback_{uuid.uuid4().hex[:8]}"
        )

        subagent = self._instance.create_subagent("general-purpose", sub_session_id)
        restore_rails = _suspend_subagent_permission_rails(subagent)
        try:
            result = await invoke_subagent_with_trace(
                subagent,
                inputs={"query": query, "conversation_id": sub_session_id},
                session=parent_session,
                source_label="subagent:skill_turbo_fallback",
            )
        finally:
            restore_rails()

        output = ""
        if isinstance(result, dict):
            if result.get("result_type") == "interrupt":
                raise RuntimeError(
                    "[spawn_fallback] fallback subagent ended with unresolved "
                    f"HITL interrupt (interrupt_ids={result.get('interrupt_ids')}); "
                    "no output produced"
                )
            output = result.get("output", "") or ""
        return str(output)

    async def prepare_plan_pause_for_request(self, request: AgentRequest) -> None:
        """On next agent.plan message after cancel: clear task_plan, inject decision prompt, clear flag."""
        if self._instance is None:
            logger.info(
                "[JiuWenClaw][DIAG] prepare_plan_pause: EARLY RETURN (adapter._instance is None) "
                "request_id=%s session_id=%s",
                getattr(request, "request_id", ""), getattr(request, "session_id", ""),
            )
            return

        session_id = str(request.session_id or "").strip()
        if not session_id:
            logger.info(
                "[JiuWenClaw][DIAG] prepare_plan_pause: EARLY RETURN (no session_id) request_id=%s",
                getattr(request, "request_id", ""),
            )
            return

        params = request.params if isinstance(getattr(request, "params", None), dict) else None
        if params is None:
            logger.info(
                "[JiuWenClaw][DIAG] prepare_plan_pause: EARLY RETURN (no params) request_id=%s session_id=%s",
                getattr(request, "request_id", ""), session_id,
            )
            return

        mode = str(params.get("mode", "agent.plan") or "agent.plan").strip()
        if mode not in ("agent", "agent.plan"):
            logger.info(
                "[JiuWenClaw][DIAG] prepare_plan_pause: EARLY RETURN (mode=%s not in agent/agent.plan) "
                "request_id=%s session_id=%s",
                mode, getattr(request, "request_id", ""), session_id,
            )
            return
        logger.info(
            "[JiuWenClaw][DIAG] prepare_plan_pause: proceeding mode=%s session_id=%s",
            mode, session_id,
        )

        # _interaction_session 是 before_invoke 实际读取的运行时 session，
        # 透传让哨兵标志落在 before_invoke 看得到的地方。
        runtime_session = getattr(self._instance, "_interaction_session", None)

        # [PERF] 轻量负过滤:plan-pause 标志几乎恒空。先查运行时 session 内存
        # 与文件标志(便宜),双空即返回——免去为读标志建临时 session 做全量
        # checkpoint restore + post_run save。任一命中或判定失败再走全量路径。
        if adapter_ckpt_light_enabled():
            _paused_cheap = False
            try:
                if runtime_session is not None:
                    _paused_cheap, _ = read_plan_pause_from_session(runtime_session)
                if not _paused_cheap:
                    _paused_cheap, _ = read_plan_pause_from_file(
                        Path(self._workspace_dir), session_id
                    )
            except Exception as _exc:  # noqa: BLE001 - 判定失败退回全量路径
                logger.debug(
                    "[JiuWenSwarmDeepAdapter] plan pause light check failed, "
                    "fallback to full path: %s",
                    _exc,
                )
                _paused_cheap = True  # 无法排除,走原路径
            if not _paused_cheap:
                return

        from openjiuwen.core.session.agent import create_agent_session
        session = create_agent_session(session_id=session_id, card=self._instance.card)
        await session.pre_run(inputs=None)
        try:
            # 哨兵：已有其他恢复机制注入则跳过。经 SessionFlagProxy 同时查
            # 临时 session（磁盘态）与运行时 session（in-memory 态），避免
            # 同一请求周期内 interrupt_resume 先跑标到 runtime_session 而临时
            # session 读不到。
            flag_proxy = build_flag_proxy(session, runtime_session)
            if is_interrupt_recovery_injected(flag_proxy):
                return

            paused, snapshot = read_plan_pause_from_session(session)
            # CP may have been overwritten by the aborted stream; fall back to disk.
            if not paused:
                try:
                    paused, snapshot = read_plan_pause_from_file(
                        Path(self._workspace_dir), session_id
                    )
                except Exception as file_exc:
                    logger.debug(
                        "[JiuWenSwarmDeepAdapter] read plan pause file failed session=%s: %s",
                        session_id,
                        file_exc,
                    )
            if not paused:
                return

            state = self._instance.load_state(session)
            if clear_task_plan_on_state(state):
                self._instance.save_state(session, state)

            has_new_file = _has_uploaded_file(params)
            decision = build_paused_plan_decision_prompt_from_session_snapshot(
                self._resolve_runtime_language(),
                snapshot,
                has_new_file=has_new_file,
            )
            merge_supplementary_into_request_params(params, decision)
            clear_plan_pause_on_session(session)
            try:
                clear_plan_pause_file(Path(self._workspace_dir), session_id)
            except Exception as file_exc:
                logger.debug(
                    "[JiuWenSwarmDeepAdapter] clear plan pause file failed session=%s: %s",
                    session_id,
                    file_exc,
                )
            # 哨兵经 proxy 同时标临时 session（落盘兜底）与运行时 session
            # （before_invoke 看得见）
            mark_interrupt_recovery_injected(flag_proxy)
            await post_agent_execute_for_session(session, self._checkpointer)

            logger.info(
                "[JiuWenSwarmDeepAdapter] plan pause decision prompt injected session=%s",
                session_id,
            )
        except Exception as exc:
            logger.warning(
                "[JiuWenSwarmDeepAdapter] prepare_plan_pause_for_request failed session_id=%s: %s",
                session_id,
                exc,
                exc_info=True,
            )
        finally:
            await session.post_run()

    async def prepare_interrupt_resume_for_request(self, request: AgentRequest) -> None:
        """On agent.plan continue/resume: inject todo resume guidance when active todos exist."""
        if self._instance is None:
            logger.info(
                "[JiuWenClaw][DIAG] prepare_interrupt_resume (adapter): EARLY RETURN "
                "(adapter._instance is None) request_id=%s session_id=%s",
                getattr(request, "request_id", ""), getattr(request, "session_id", ""),
            )
            return
        # _interaction_session 是 before_invoke 实际读取的运行时 session，
        # 透传让哨兵标志落在 before_invoke 看得到的地方。
        runtime_session = getattr(self._instance, "_interaction_session", None)
        await prepare_interrupt_resume_for_request(
            self, request, runtime_session=runtime_session
        )

    async def prepare_stale_todo_cleanup_for_new_request(self, request: AgentRequest) -> bool:
        """Bump the todo generation token before a fresh non-resume user turn."""
        if self._instance is None:
            logger.info(
                "[JiuWenClaw][DIAG] prepare_stale_todo_cleanup (adapter): EARLY RETURN "
                "(adapter._instance is None) request_id=%s session_id=%s",
                getattr(request, "request_id", ""), getattr(request, "session_id", ""),
            )
            return False
        # _interaction_session 是 before_invoke 实际读取的运行时 session。
        # 把它透传给清理逻辑，让 generation token 落在广播层看得到的地方。
        runtime_session = getattr(self._instance, "_interaction_session", None)
        return await prepare_stale_todo_cleanup_for_request(
            request,
            agent_card=self._instance.card,
            runtime_session=runtime_session,
        )

    async def _freeze_checkpoint_before_abort(
        self,
        session_id: str,
        *,
        reason: str,
        persist_checkpoint: bool = False,
    ) -> None:
        """Persist in-progress context before interrupt abort (plan mode only)."""
        if not session_id or self._instance is None:
            return
        if self._task_planning_rail is None:
            return

        sid, aid = self._env_ns_ids()
        ns_token = None
        overlay_token = None
        try:
            try:
                ns_token = bind_agent_env_ns(sid, aid)
                overlay = build_effective_env_overlay(service_id=sid, agent_id=aid)
                overlay_token = bind_task_env_overlay(overlay)
            except Exception as exc:
                logger.warning(
                    "[JiuWenSwarmDeepAdapter] checkpoint %s env overlay bind failed "
                    "session_id=%s: %s (skipping freeze to allow interrupt abort)",
                    reason,
                    session_id,
                    exc,
                    exc_info=True,
                )
                return

            freeze_session = None
            freeze_owned = False
            try:
                freeze_session, freeze_owned = await _resolve_session_for_checkpoint(
                    self._instance,
                    session_id,
                    card=self._instance.card,
                )
                if freeze_owned:
                    await freeze_session.pre_run(inputs=None)
                context_engine = resolve_context_engine(self._instance)
                if context_engine is not None and freeze_session is not None:
                    actual_session = getattr(freeze_session, "_parent", freeze_session) or freeze_session
                    await context_engine.save_contexts(actual_session)
                    recover_inner = getattr(
                        getattr(self._instance, "_interaction_session", None), "_inner", None
                    )
                    self._validate_checkpointer_consistency(
                        self._get_adapter_checkpointer(),
                        _cron_execution_checkpointer(recover_inner),
                    )
                    await post_agent_execute_for_session(freeze_session, self._checkpointer)
            except Exception as exc:
                logger.warning(
                    "[JiuWenSwarmDeepAdapter] checkpoint %s freeze failed session_id=%s: %s",
                    reason,
                    session_id,
                    exc,
                    exc_info=True,
                )
        finally:
            if overlay_token is not None:
                reset_task_env_overlay(overlay_token)
            if ns_token is not None:
                reset_agent_env_ns(ns_token)

    async def _clear_session_persisted_interrupt_state(
        self,
        session_id: str | None,
        *,
        reason: str,
        clear_todo_resume_snapshot_pending: bool = False,
        terminal_phase: str | None = None,
    ) -> None:
        """清理持久化中断状态；``terminal_phase`` 非空时同时落中断状态机终态。

        cancel/supplement 进入终态（cancelled / supplemented）后，同 session
        的旧卡片应答会被 ``guard_stale_interrupt_response`` 拒绝，不再误入
        runtime 重放（防"点一张生一张"与死卡点击）。
        """
        if not session_id:
            return
        if self._instance is None:
            return

        try:
            from openjiuwen.core.session.agent import create_agent_session
            session = create_agent_session(session_id=session_id, card=self._instance.card)
            await session.pre_run(inputs=None)
            # 清理/落终态统一走 flag proxy：临时 session（post_agent_execute
            # 落盘 checkpointer）与运行时 _interaction_session（内存态）同时
            # 生效——这些标志标记时均经 proxy 双写，只清临时 session 会在
            # 运行时内存里留下 stale 值（下一条消息仍可能误判 resume）。
            runtime_session = getattr(self._instance, "_interaction_session", None)
            flag_proxy = build_flag_proxy(session, runtime_session)
            clear_session_interrupt_state(flag_proxy)
            clear_interrupt_recovery_injected(flag_proxy)
            if clear_todo_resume_snapshot_pending:
                set_todo_resume_snapshot_pending(flag_proxy, pending=False)
            if terminal_phase is not None:
                # 终态同样经 proxy 双写；新卡片发出时会重开为 paused。
                if terminal_phase == PHASE_SUPPLEMENTED:
                    mark_interrupt_supplemented(flag_proxy, reason=reason)
                else:
                    mark_interrupt_cancelled(flag_proxy, reason=reason)
                # 终态：全部活卡转死卡——后续任何旧卡应答都会被活性卡守卫拒绝。
                self._invalidate_all_hitl_card_instances()
            await post_agent_execute_for_session(session, self._checkpointer)
            # 同时清理 SkillTurbo 自己的 resume 上下文，避免下次 plain chat 时
            # 误命中"resume 路径"。显式传 card：真实 Session 无公开 card 属性，
            # 隐式提取恒为 None 会退回默认键 fallback，清不到隔离键（R1 引信）。
            try:
                from jiuwenswarm.server.runtime.skill_turbo.resume_context import (
                    ResumeContextManager,
                )

                _card = getattr(getattr(self, "_instance", None), "card", None)
                await ResumeContextManager(session, card=_card).clear()
            except Exception:
                logger.debug(
                    "[JiuWenSwarmDeepAdapter] clear skill_turbo resume ctx failed",
                    exc_info=True,
                )
            await session.post_run()
            logger.info(
                "[JiuWenSwarmDeepAdapter] %s: cleared persisted interrupt state session_id=%s",
                reason,
                session_id,
            )
        except Exception as exc:
            logger.warning(
                "[JiuWenSwarmDeepAdapter] %s: clear persisted interrupt state failed session_id=%s error=%s",
                reason,
                session_id,
                exc,
            )


    def _context_usage_fields(self, session_id: str) -> tuple[float | None, int | None]:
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
            logger.debug(
                "[JiuWenSwarmDeepAdapter] DeepAgent.get_context_usage in usage_summary failed",
                exc_info=True,
            )
        if context_window_tokens is None:
            try:
                from openjiuwen.core.context_engine.context.context_utils import ContextUtils
                model_name = (
                    getattr(self._model_request_config, "model_name", "") or ""
                    if self._model_request_config else ""
                )
                cw_fallback = ContextUtils.resolve_context_max(model_name=model_name)
                if cw_fallback > 0:
                    context_window_tokens = cw_fallback
            except Exception:
                logger.debug(
                    "[JiuWenSwarmDeepAdapter] ContextUtils.resolve_context_max fallback failed",
                    exc_info=True,
                )
        return context_usage_percent, context_window_tokens

    def _log_and_make_usage_summary_chunk(
        self,
        *,
        request_id: str,
        channel_id: str,
        session_id: str,
        usage_accumulator: dict[str, Any],
        perf_usage_fallback: dict[str, int] | None = None,
    ) -> AgentResponseChunk | None:
        if merge_perf_summary_usage_fallback(usage_accumulator, perf_usage_fallback):
            logger.info(
                "[JiuWenSwarmDeepAdapter] recovered missing llm_usage from perf summary: "
                "request_id=%s session_id=%s usage=%s",
                request_id,
                session_id,
                perf_usage_fallback,
            )
        summary = _format_llm_usage_summary(usage_accumulator)
        logger.info(
            "[JiuWenSwarmDeepAdapter] llm_usage summary: request_id=%s session_id=%s usage=%s",
            request_id,
            session_id,
            summary,
        )
        if usage_accumulator["total_tokens"] <= 0:
            return None
        payload: dict[str, Any] = {
            "event_type": "chat.usage_summary",
            "session_id": session_id,
            "usage": summary,
            "model": self._resolve_usage_model_name(),
        }
        context_usage_percent, context_window_tokens = self._context_usage_fields(session_id)
        if context_usage_percent is not None:
            payload["usage_percent"] = context_usage_percent
        if context_window_tokens is not None:
            payload["context_window_tokens"] = context_window_tokens
        return AgentResponseChunk(
            request_id=request_id,
            channel_id=channel_id,
            payload=payload,
            is_complete=False,
        )


    async def stop_interaction(self) -> None:
        """Stop this adapter's DeepAgent interaction loop if it was started."""
        if self._instance is None:
            return
        await self._instance.stop()

    async def cleanup(self) -> None:
        """Release adapter-owned external runtime resources."""
        # Guard 装配在 DeepAgent 实例上（见 assemble_guarded_agent），不是 adapter 自身；
        # 读错对象会让 manager 永不关闭，原生注入会话与授权缓存泄漏到下一个会话。
        instance = getattr(self, "_instance", None)
        dll_manager = getattr(instance, "dll_guard_manager", None)
        if dll_manager is not None:
            instance.dll_guard_manager = None
            from jiuwenswarm.server.runtime.runtime_guard import release_manager

            await release_manager(self._parent_session_id, dll_manager)
        await self._cancel_evolution_watchers()
        eternal_conversation_rail = getattr(self, "_eternal_conversation_rail", None)
        if eternal_conversation_rail is not None:
            try:
                await eternal_conversation_rail.close()
            except Exception as exc:
                logger.warning(
                    "[JiuWenSwarmDeepAdapter] eternal conversation cleanup failed: %s", exc
                )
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
            for handle in self._prepared_session_timers().values():
                handle.cancel()
            self._prepared_session_timers().clear()
            self._session_adapters.clear()
            self._session_adapter_locks.clear()
            self._parked_session_adapter_locks().clear()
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
            clear_session_skill_state(str(self._parent_session_id or "").strip(), local_only=True)
            self._forget_skill_sleep_session(str(self._parent_session_id or "").strip())
        # 任务规划 rail 的 todo 工具按实例唯一 id 注册在进程级 resource_mgr，
        # purge 的 owner 后缀模式覆盖不到；随 adapter 生命周期逐条注销，
        # 否则残留工具经 sys_operation 钉住整棵会话对象图（每会话 ~100KB）。
        # 对两种 adapter 形态都执行，且不影响上方 else 分支的既有清理。
        task_planning_rail = getattr(self, "_task_planning_rail", None)
        rail_close = getattr(task_planning_rail, "close", None)
        if callable(rail_close):
            try:
                rail_close()
            except Exception as exc:
                logger.warning(
                    "[JiuWenSwarmDeepAdapter] task planning rail deregister failed: %s",
                    exc,
                )
        try:
            await self._sync_personal_context_rail("cleanup")
        except BaseException as exc:  # noqa: BLE001
            logger.warning(
                "[JiuWenSwarmDeepAdapter] PersonalContextRail cleanup failed: %s",
                exc,
            )
        self._teardown_agent_owned_tools()
        await self._release_session_agent_callbacks()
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
        self._purge_session_scoped_registry_entries()

    def _purge_session_scoped_registry_entries(self) -> None:
        """issue#5240 止血:会话级注册的全局资源表条目按后缀批量注销。

        会话 adapter 构建时以 ``{name}_{owner}``（owner="{card}_s_{session}"，
        见 _tool_owner_id）向 Runner.resource_mgr 注册 stateful 工具卡——id
        内嵌会话键、每会话唯一。teardown_tools 只摘 ability_manager 侧 owner
        命名的条目，resource_mgr 里会话后缀形态没有注销路径，逐出后永驻
        （census 实证 gc.collect 后仍 +20 ToolCard/会话，RSS 线性涨至 OOM）。

        只覆盖 ToolCard：AgentCard 不进 _id_to_card（resource_mgr.add_agent
        仅 BaseTeam 体系调用，本服务团队运行时走 TeamRuntimeManager），其堆
        对象滞留由 _release_session_agent_callbacks 承担。匹配用
        ``{name}_{owner}`` 精确重构而非裸 endswith：session key 为客户端可
        控字符串，裸后缀匹配存在会话 B 的 key 字面以会话 A 的 owner 段结尾
        时误删 B 在用工具的理论窗口。
        """
        if not self._is_session_scoped_adapter:
            return
        try:
            owner = self._tool_owner_id()
            rm = Runner.resource_mgr
            id_to_card = getattr(rm, "_id_to_card", None) or {}
            suffix = f"_{owner}"
            stale: list[str] = []
            for rid in id_to_card:
                card = id_to_card.get(rid)
                if not rid.endswith(suffix):
                    continue
                if rid != f"{getattr(card, 'name', '')}_{owner}":
                    continue
                stale.append(rid)
            if not stale:
                return
            removed = 0
            for rid in stale:
                try:
                    rm.remove_tool(rid)
                    removed += 1
                except Exception as exc:  # noqa: BLE001 - 单条失败不中止
                    logger.warning(
                        "[JiuWenSwarmDeepAdapter] session registry purge "
                        "failed: id=%s error=%s", rid, exc,
                    )
            logger.info(
                "[JiuWenSwarmDeepAdapter] session registry purged: owner=%s "
                "removed=%d/%d", owner, removed, len(stale),
            )
        except Exception as exc:  # noqa: BLE001 - 止血路径不阻塞 cleanup
            logger.warning(
                "[JiuWenSwarmDeepAdapter] session registry purge error: %s", exc
            )

    async def _release_session_agent_callbacks(self) -> None:
        """issue#5240 止血:反注册会话内全部 agent 实例的回调。

        BaseAgent.__init__ 以实例命名空间(uuid4)向进程全局
        Runner.callback_framework 注册 rail/hook 回调,agent 无任何生命周期
        方法反注册——空闲逐出后 CallbackInfo 持 bound method 把整个 agent
        对象图钉死(census 实证:_callbacks items 与存活 CallbackInfo 总数
        一一相等,~144 个/会话,AbilityManager/ToolCard/ContextEngine/PromptSection
        全被连带滞留,RSS 线性涨至 OOM)。

        从 self._instance 出发做有界 BFS(只走前向引用,不触全局表),收集
        _agent_callback_manager 后逐个 clear()——按实例命名空间整组反注册。
        BFS 显式跳过 adapter 对象:skill_turbo 启用时(出厂默认开) rail 持
        本 adapter 引用,经 _session_parent_adapter/_session_adapters 回边可
        达常驻 root agent 与其他活跃会话的实例,误清其回调且 rail 无重注册
        自愈。agent-core 提供 BaseAgent.aclose 时优先调用(实例+内裹 react
        agent+子代理控制一并释放),BFS 保留作残余清扫(clear 幂等,旧版
        core 无 aclose 时 BFS 独立兜底)。
        """
        if not self._is_session_scoped_adapter or self._instance is None:
            return
        try:
            instance_close = getattr(self._instance, "aclose", None)
            if instance_close is not None:
                try:
                    await instance_close()
                except Exception as exc:  # noqa: BLE001 - 失败降级 BFS
                    logger.warning(
                        "[JiuWenSwarmDeepAdapter] session instance aclose "
                        "failed: %s", exc,
                    )
            from types import BuiltinFunctionType, FunctionType, MethodType, ModuleType

            managers: list = []
            seen: set[int] = set()
            stack: list = [self._instance]
            while stack and len(seen) < 4000:
                obj = stack.pop()
                obj_id = id(obj)
                if obj_id in seen:
                    continue
                seen.add(obj_id)
                if isinstance(
                    obj, (type, ModuleType, FunctionType, MethodType, BuiltinFunctionType)
                ):
                    continue
                if isinstance(obj, JiuWenSwarmDeepAdapter):
                    # 切断 adapter 回边:StreamEventRail._skill_turbo_adapter、
                    # _session_parent_adapter、_session_adapters 均以 adapter
                    # 对象为载体,跳过即全部不可达(CR-1)。
                    continue
                manager = getattr(obj, "_agent_callback_manager", None)
                if manager is not None and id(manager) not in seen:
                    seen.add(id(manager))
                    managers.append(manager)
                if isinstance(obj, dict):
                    stack.extend(obj.values())
                elif isinstance(obj, (list, tuple, set, frozenset)):
                    stack.extend(obj)
                else:
                    try:
                        stack.extend(vars(obj).values())
                    except TypeError:
                        pass
            released = 0
            for manager in managers:
                try:
                    await manager.clear()
                    released += 1
                except Exception as exc:  # noqa: BLE001 - 单个失败不中止
                    logger.warning(
                        "[JiuWenSwarmDeepAdapter] session agent callback release "
                        "failed: error=%s", exc,
                    )
            if managers:
                logger.info(
                    "[JiuWenSwarmDeepAdapter] session agent callbacks released: "
                    "%d/%d (session_id=%s)", released, len(managers),
                    self._parent_session_id,
                )
        except Exception as exc:  # noqa: BLE001 - 止血路径不阻塞 cleanup
            logger.warning(
                "[JiuWenSwarmDeepAdapter] session agent callback release error: %s", exc
            )

    def _collect_registered_ability_names(self) -> set[str]:
        ability_names: set[str] = set()
        for card in self._instance.ability_manager.list() or []:
            ability_name = str(getattr(card, "name", "") or "").strip()
            if ability_name:
                ability_names.add(ability_name)
        return ability_names


    async def _stop_session_interrupt_work(
        self,
        session_id: str | None,
        *,
        intent: str,
        reset_for_new_task: bool = False,
    ) -> list[dict[str, Any]]:
        """Per-session teardown: rail abort, shell kill, cancelled tool collection."""
        sid = _resolve_interrupt_session_id(session_id)
        cancelled_tasks = await self._cancel_session_agent_tasks(sid)
        cancelled_tool_results = self._collect_cancelled_tools_for_session(
            session_id,
            reset_for_new_task=reset_for_new_task,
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
    ) -> list[dict[str, Any]]:
        """Abort rail checkpoints and collect in-flight tools for *session_id*.

        Does not cancel asyncio stream producer tasks — safe for interaction
        cancel, which must keep owning the round via ``cancel_round``.
        """
        if self._stream_event_rail is None:
            return []
        sid = _resolve_interrupt_session_id(session_id)
        self._stream_event_rail.abort(session_id or sid)
        self._stream_event_rail.collect_cancelled_tool_updates(session_id or sid)
        cancelled_tool_results = self._stream_event_rail.get_cancelled_tool_results(
            session_id or sid,
        )
        self._stream_event_rail.clear_cancelled_tool_results(session_id or sid)
        if reset_for_new_task:
            self._stream_event_rail.reset_for_new_task(session_id or sid)
        return cancelled_tool_results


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
        emitted_chat_error: bool = False,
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

        ⑦ error 后 final 出站守卫：error 终态帧（chat.error / execution.error）
        已终结本轮时不再合成 final，否则前端会把 error 气泡覆盖成正常结束气泡。
        """
        del had_assistant_output  # intentionally unused; see docstring
        if emitted_terminal_chat_final:
            return False
        if emitted_chat_error:
            return False
        return not self._goal_record_is_active()


    def _plan_exit_fallback_content(self) -> str:
        if self._resolve_runtime_language() == "en":
            return "Plan approved. Exited plan mode and switched to code.normal mode."
        return "计划已获批准，已退出 plan 模式，当前处于 code.normal 模式。"

    def _reasoning_only_empty_reply_fallback(self) -> str:
        from jiuwenswarm.common.chat_final import reasoning_only_empty_reply_fallback_text

        return reasoning_only_empty_reply_fallback_text(self._resolve_runtime_language())


    def _fill_reasoning_only_empty_final_if_needed(
        self,
        parsed: dict[str, Any] | None,
        *,
        had_reasoning_output: bool,
        visible_text_since_last_final: bool,
        emitted_chat_error: bool = False,
    ) -> None:
        if emitted_chat_error:
            return
        if not _should_fill_reasoning_only_empty_final(
            parsed,
            had_reasoning_output=had_reasoning_output,
            visible_text_since_last_final=visible_text_since_last_final,
        ):
            return
        assert isinstance(parsed, dict)
        parsed["content"] = self._reasoning_only_empty_reply_fallback()


    async def _reattach_interrupt_output(self, session_id: str) -> Any | None:
        """Briefly wait for the interrupted consumer to release its output lease."""
        started = time.monotonic()
        for attempt in range(1, _INTERRUPT_OUTPUT_ATTACH_RETRY_COUNT + 1):
            await asyncio.sleep(_INTERRUPT_OUTPUT_ATTACH_RETRY_INTERVAL_SECONDS)
            interaction_stream = await self._instance.attach_output()
            if interaction_stream is not None:
                logger.info(
                    "[JiuWenSwarmDeepAdapter] interrupt output reattached: "
                    "session_id=%s attempts=%s elapsed_ms=%.1f",
                    session_id,
                    attempt,
                    (time.monotonic() - started) * 1000,
                )
                return interaction_stream
        logger.info(
            "[JiuWenSwarmDeepAdapter] interrupt output still leased; returning ACK: "
            "session_id=%s attempts=%s elapsed_ms=%.1f",
            session_id,
            _INTERRUPT_OUTPUT_ATTACH_RETRY_COUNT,
            (time.monotonic() - started) * 1000,
        )
        return None


    def _is_ack_only_dispatch(self, params: Any) -> bool:
        """Steer / follow_up prefer an existing reader when one is present."""
        mode = _resolve_input_dispatch_mode(params)
        return mode in (InputDispatchMode.STEER, InputDispatchMode.FOLLOW_UP)


    def _should_inject_into_existing_interaction(self, params: Any) -> bool:
        """Whether input must be sent even when this request cannot take the lease."""
        return self._is_ack_only_dispatch(params) or _is_interrupt_resume_dispatch(
            params
        )

    def _should_steal_output_lease(self, params: Any, *, req_method: Any = None) -> bool:
        """Whether a fresh chat.send may take over another host's output lease.

        Exclusive attach is correct for Goal attach, steer/follow_up, HITL
        resume, proactive recommendation, and team turns. Ordinary user turns
        must steal so a second Gateway replica can replace an in-flight stream
        instead of returning runtime.accepted and ending the frontend SSE.
        """
        method = getattr(req_method, "value", req_method)
        if str(method or "") == "command.goal":
            return False
        if self._should_inject_into_existing_interaction(params):
            return False
        if _wants_attach_goal(params):
            return False
        if not isinstance(params, dict):
            return True
        if str(params.get("source") or "").strip() == "proactive_recommendation":
            return False
        mode = str(params.get("mode") or "").strip().lower()
        if mode in {"team", "code.team", "team.plan"}:
            return False
        return True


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

    def _revoke_main_skill_authorization(
        self,
        session_id: str | None,
        *,
        reason: str,
    ) -> None:
        """任务终止路径回收主会话动态授权（Grant 失活 + 子代理委托审批取消）。"""
        try:
            from jiuwenswarm.agents.harness.common.rails.permissions.skill_authorization.runtime import (
                revoke_main_scope,
            )

            rail = getattr(self, "_skill_active_state_rail", None)
            root = rail.sessions_root if rail is not None else None
            revoke_main_scope(session_id, reason=reason, sessions_root=root)
        except Exception:  # noqa: BLE001 — 不影响原取消/异常流程
            logger.warning(
                "[JiuWenSwarmDeepAdapter] dynamic authorization cleanup failed",
                exc_info=True,
            )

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
                        await self._evict_idle_session_adapters()
            else:
                # pause/resume：需要 session-scoped adapter 的 StreamEventRail，按原逻辑创建。
                session_adapter = await self._get_or_create_session_adapter(
                    request.session_id, request=request
                )
                try:
                    return await session_adapter.process_interrupt(request)
                finally:
                    await self._evict_idle_session_adapters()

        intent = request.params.get("intent", "cancel")
        new_input = request.params.get("new_input")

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
            return await self._process_interaction_interrupt(request, intent, new_input)

        # Session guard: only execute interrupt operations if the target session
        # is currently active on this adapter. Without this guard, a shared adapter
        # (cached by mode:sub_mode:project_dir) would abort/pause ALL concurrent
        # sessions when any one session is interrupted.
        # Normalize session_id the same way process_message_*_impl does, so that
        # an empty-string or None request.session_id doesn't bypass the guard.
        _normalized_sid = _resolve_interrupt_session_id(request.session_id)
        _session_is_active = self._is_session_active(_normalized_sid)
        if not _session_is_active and intent in ("pause", "resume"):
            logger.info(
                "[JiuWenSwarmDeepAdapter] interrupt(%s):",
                "session=%s not active on this adapter, ",
                "skipping pause/resume (active_sessions=%s)",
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
        updated_todos = None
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
            session_id = str(request.session_id or "").strip()
            if session_id and self._instance is not None and self._task_planning_rail is not None:
                try:
                    await self._freeze_checkpoint_before_abort(
                        session_id, reason="supplement", persist_checkpoint=True
                    )
                except Exception as exc:
                    logger.warning(
                        "[JiuWenSwarmDeepAdapter] interrupt(supplement): checkpoint freeze failed "
                        "session_id=%s: %s (continuing abort)",
                        session_id, exc, exc_info=True,
                    )
            cancelled_tool_results = await self._stop_session_interrupt_work(
                request.session_id,
                intent="supplement",
            )
            if _session_is_active:
                # Global abort is safe only when this session has work in flight.
                # When inactive, another session may have just started — aborting
                # the shared DeepAgent would kill it as collateral damage.
                await self._abort_shared_agent_if_safe(_normalized_sid, "supplement")
            self._revoke_main_skill_authorization(
                request.session_id,
                reason="task_supplemented",
            )
            # 清理持久化的中断状态（哨兵 / SkillTurbo resume ctx），但保留 todo；
            # 同时落状态机终态 supplemented —— 旧卡片应答将被守卫拒绝
            await self._clear_session_persisted_interrupt_state(
                request.session_id,
                reason="interrupt(supplement)",
                clear_todo_resume_snapshot_pending=True,
                terminal_phase=PHASE_SUPPLEMENTED,
            )
            # 不清理 todo — 保留给新任务继续
            logger.info(
                "[JiuWenSwarmDeepAdapter] interrupt(supplement): 已停止执行 request_id=%s",
                request.request_id,
            )
            message = "任务已切换"

        else:
            # cancel（默认）：终止当前正在运行的 agent 任务 + 清理 todos。
            # 必须同时调用 rail.abort() 和 instance.abort()，否则流式模式下
            # DeepAgent 的 _run_task_loop_stream 后台 Task 不会停止
            # （stream_task.cancel() 只取消了 chunk 转发 Task，不影响 _stream_process）。
            # SessionManager.cancel_session_task 仅管理非流式队列 Task，对流式后台 Task 无效。
            session_id = str(request.session_id or "").strip()
            is_plan_mode = self._task_planning_rail is not None
            # plan 模式：abort 前 freeze + 落盘，保留 cancel 前 tool/assistant 上下文
            if is_plan_mode and session_id and self._instance is not None:
                try:
                    await self._freeze_checkpoint_before_abort(
                        session_id, reason="cancel", persist_checkpoint=True
                    )
                except Exception as exc:
                    logger.warning(
                        "[JiuWenSwarmDeepAdapter] interrupt(cancel): checkpoint freeze failed "
                        "session_id=%s: %s (continuing abort)",
                        session_id, exc, exc_info=True,
                    )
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
            self._revoke_main_skill_authorization(
                request.session_id,
                reason="task_cancelled",
            )
            logger.info(
                "[JiuWenSwarmDeepAdapter] interrupt(cancel): 已设置 abort 并解除 pause 阻塞"
            )

            updated_todos = None
            if request.session_id:
                try:
                    updated_todos = await self._cancel_pending_todos(request.session_id)
                except Exception as exc:
                    logger.warning("[JiuWenSwarmDeepAdapter] 标记 todo cancelled 失败: %s", exc)

                # 清理持久化的中断状态（哨兵 / plan_pause / SkillTurbo resume ctx）；
                # 同时落状态机终态 cancelled —— 旧卡片应答将被守卫拒绝
                await self._clear_session_persisted_interrupt_state(
                    request.session_id,
                    reason="interrupt(cancel)",
                    clear_todo_resume_snapshot_pending=True,
                    terminal_phase=PHASE_CANCELLED,
                )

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

        # SkillTurbo HITL 终止语义：cancel/supplement 在终止 executor
        # （_stop_session_interrupt_work + _abort_shared_agent_if_safe）之后
        # 再清 pending 的 skill_acceleration_exec interrupt 状态（产物保留）。
        # 顺序不能反：fresh 执行中被 cancel 时 executor 可能在退出前落盘
        # resume_ctx（HITL 中断点写入），先清会被覆盖，下一条消息仍命中
        # 残留断点重放被取消任务。
        if intent in ("cancel", "supplement"):
            await self._clear_pending_skill_turbo_hitl(request.session_id)

        payload = {
            "event_type": "chat.interrupt_result",
            "intent": intent,
            "success": success,
            "message": message,
        }

        if new_input:
            payload["new_input"] = new_input

        # cancel 后附带更新的 todo 列表，通知前端刷新
        if intent not in ("pause", "resume", "supplement") and updated_todos is not None:
            payload["todos"] = updated_todos

        # cancel 后附带被中断的工具执行结果，通知前端更新状态
        if cancelled_tool_results:
            payload["cancelled_tools"] = cancelled_tool_results
            # 写入历史记录，确保刷新网页后工具状态正确显示
            _append_cancelled_tools_to_history(request, cancelled_tool_results)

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
    ) -> "AgentResponse":
        """Handle cancel/supplement for an interaction-managed session.

        Closing the owning interaction output stream is the primary shutdown
        path for streaming hosts.  This unary handler is the idempotent
        fallback: ``cancel_round`` aborts the current user or goal attempt
        without clearing GoalRecord.  For user cancel, pause an ACTIVE goal
        first so the GoalBar stops continuing after the round is aborted.
        """
        paused_goal_payload: dict[str, Any] | None = None
        if intent == "cancel":
            try:
                goal_manager = self._get_goal_manager()
                if goal_manager is not None:
                    record = await goal_manager.get()
                    status = getattr(record, "status", None) if record is not None else None
                    if status is GoalStatus.ACTIVE:
                        paused = await goal_manager.pause()
                        paused_goal_payload = _goal_record_payload(paused)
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
        # Interaction-managed 路径是流式宿主的主取消路径，同样回收动态授权。
        self._revoke_main_skill_authorization(
            request.session_id,
            reason="task_supplemented" if intent == "supplement" else "task_cancelled",
        )
        # cancel 同样要 discard 暂停在 ask_user interrupt 上的纯 ask_user 轮：
        # cancel_round 只中止"正在跑的 attempt"、不动暂停态 round ownership（故
        # cancelled=False），残留的 _loop_session.INTERRUPTION_KEY 会让下一条
        # chat.send 被当 resume 输入塞进 rail.resolve_interrupt，非 dict 的"再改改"
        # parse 失败被当 skip 了结 → 不弹卡直接重生成（Bug2）。复用 supplement 的
        # 清理：内存 INTERRUPTION_KEY 置 None + pop 掉 pending ask_user AI 消息。
        # 非纯 ask_user 轮 / 无 pending 时方法自带守卫返回 False，零回归。
        should_drop_ask_user = intent == "cancel" or (
            intent == "supplement" and isinstance(new_input, str) and new_input.strip()
        )
        if should_drop_ask_user:
            await self._drop_pending_pure_ask_user_round(request.session_id)
        # 与非 interaction 路径对齐：清理持久化中断状态（哨兵 / plan_pause /
        # SkillTurbo resume ctx）并落状态机终态，否则取消后残留的
        # INTERRUPTION_KEY / resume_ctx 会把下一条消息误判为 resume 输入，
        # 且旧卡片应答不会被守卫拒绝（历史死循环 bug 的根因之一）。
        if request.session_id:
            await self._clear_session_persisted_interrupt_state(
                request.session_id,
                reason=f"interrupt({intent})",
                clear_todo_resume_snapshot_pending=True,
                terminal_phase=(
                    PHASE_SUPPLEMENTED if intent == "supplement" else PHASE_CANCELLED
                ),
            )
        # SkillTurbo HITL 终止语义：cancel_round 终止 round 之后再清 pending 的
        # skill_acceleration_exec interrupt 状态（产物保留）。顺序不能反：
        # fresh 执行中被 cancel 时 executor 可能在退出前落盘 resume_ctx
        # （HITL 中断点写入），先清会被覆盖，下一条消息仍命中残留断点重放
        # 被取消任务。
        await self._clear_pending_skill_turbo_hitl(request.session_id)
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
            _append_cancelled_tools_to_history(request, cancelled_tool_results)

        # Best-effort todo cancellation for user cancel (does not touch runtime).
        if cancelled and intent == "cancel" and request.session_id:
            try:
                updated_todos = await self._cancel_pending_todos(request.session_id)
                if updated_todos is not None:
                    payload["todos"] = updated_todos
            except Exception as exc:
                logger.warning(
                    "[JiuWenSwarmDeepAdapter] 标记 todo cancelled 失败: %s", exc,
                )

        return AgentResponse(
            request_id=request.request_id,
            channel_id=request.channel_id,
            ok=True,
            payload=payload,
            metadata=request.metadata,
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
        # Safety net: cancel again in case new scheduler tasks were spawned
        # between the first cancel and abort().
        self._cancel_scheduler_running_tasks()


    def _has_valid_model_config(self, requested_model_name: str = "") -> bool:
        """检查本次请求实际会使用的模型配置是否有效。"""
        return _model_looks_usable(
            self._resolve_model_by_name(requested_model_name)
        )

    @classmethod
    def is_working(cls, session_tasks: dict[str, asyncio.Task],
                   session_queues: dict[str, asyncio.PriorityQueue]) -> bool:
        """返回 Agent 是否正在工作.

        用于沙箱保活校验，一旦发现任何活跃状态立即返回 True.

        判断维度：
        1. 非流式任务：_session_tasks 中正在执行的 Task
        2. 待处理消息：_session_queues 中队列的消息数
        3. Team 流式任务：TeamManager._stream_tasks 中正在执行的 Team 模式流式任务
        4. Team monitors：TeamManager._team_monitors 中正在运行的监控处理器
        5. ACP 待响应请求：AcpOutputManager._pending 中等待用户响应的 ACP 工具请求

        Returns:
            bool: 是否正在工作
        """
        # 检查正在执行的非流式任务
        for task in session_tasks.values():
            if task is not None and not task.done():
                return True

        # 检查队列中待处理的消息
        for queue in session_queues.values():
            if queue.qsize() > 0:
                return True

        # 检查 Team 模式下的流式任务和 monitors
        try:
            from jiuwenswarm.agents.harness.team import get_team_manager
            team_manager = get_team_manager()
            for task in team_manager._stream_tasks.values():  # pylint: disable=protected-access
                if task is not None and not task.done():
                    return True
            for monitor in team_manager._team_monitors.values():  # pylint: disable=protected-access
                if monitor is not None and monitor.is_running:
                    return True
        except Exception:
            pass

        # 检查 ACP 待响应请求
        try:
            from jiuwenswarm.agents.harness.common.tools.acp_output_tools import get_acp_output_manager
            if len(get_acp_output_manager()._pending) > 0:  # pylint: disable=protected-access
                return True
        except Exception:
            pass

        return False

    async def handle_user_answer(self, request: AgentRequest) -> AgentResponse:
        """Handle chat.user_answer request."""
        if not self._is_session_scoped_adapter:
            session_adapter = await self._get_or_create_session_adapter(
                request.session_id, request=request
            )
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
        elif _is_interrupt_skill_evolution_approval_params(request_id, request.params):
            logger.warning(
                "[JiuWenSwarmDeepAdapter] interrupt evolution approval received via "
                "chat.user_answer; gateway should route it as chat.send: request_id=%s",
                request_id,
            )
        elif _is_regular_skill_evolution_approval_params(request.params):
            resolved = await self._handle_evolution_approval(request_id, answers)
        elif _is_subagent_approval_answer(request_id, request.params):
            # 子代理委托审批（Skill 加载/工具权限）：按 source 或 request_id 前缀
            # 路由回主会话的 SubagentApprovalRegistry pending Future。
            resolved = _resolve_subagent_approval_answer(request, request_id, answers)
            if resolved:
                # Legacy chat.user_answer fallback must mark the phase as well;
                # otherwise this channel still logs paused -> paused.
                self._mark_interrupt_resumed_inmemory(
                    source=resolve_subagent_approval_source(request_id, request.params)
                )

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
            session_adapter = await self._get_or_create_session_adapter(
                request.session_id, request=request
            )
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
            ok, reason = await team_manager.interact(session_id, msg)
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
            session_adapter = await self._get_or_create_session_adapter(
                request.session_id, request=request
            )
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
            pending_snapshots = getattr(rail, "_pending_approval_snapshots", None)
            pending = (
                pending_snapshots.get(request_id)
                if isinstance(pending_snapshots, dict)
                else None
            )
            skill_for_rebuild = str(getattr(pending, "skill_name", "") or "").strip()
            await approve_evolution_records(
                rail,
                request_id,
                approved_record_ids,
                legacy_fallback=True,
            )
            logger.info("[JiuWenSwarmDeepAdapter] evolution approval accepted: request_id=%s", request_id)
            if skill_for_rebuild:
                self._queue_auto_rebuild_skill(
                    skill_for_rebuild,
                    source=AUTO_REBUILD_SOURCE_MANUAL,
                    request_id=request_id,
                    push_metrics=False,
                )
                self._schedule_pending_auto_rebuild(request_id)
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


    async def handle_team_skill_evolve_approval(
        self,
        request_id: str,
        answers: list,
        session_id: str | None = None,
        channel_id: str | None = None,
    ) -> bool:
        rail = find_team_skill_rail(request_id, channel_id)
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
                from jiuwenswarm.agents.harness.team import reload_team_skill_views_across_managers

                await reload_team_skill_views_across_managers(session_id)
            except Exception as exc:
                logger.warning("[JiuWenSwarmDeepAdapter] team shared skill link refresh after approval failed: %s", exc)
            logger.info("[JiuWenSwarmDeepAdapter] team skill evolve accepted: request_id=%s", request_id)
        else:
            await reject_evolution_records(rail, request_id)
            logger.info("[JiuWenSwarmDeepAdapter] team skill evolve rejected: request_id=%s", request_id)

        await _push_team_skill_evolve_resolution_status(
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
        rail = find_team_skill_rail(request_id, channel_id)
        if rail is None:
            logger.warning("[JiuWenSwarmDeepAdapter] team simplify approval failed: no TeamSkillEvolutionRail")
            return False

        accepted = answers_select_option(answers, EVOLUTION_EXECUTE_LABELS)
        if accepted:
            await rail.on_approve_simplify(request_id)
            try:
                from jiuwenswarm.agents.harness.team import reload_team_skill_views_across_managers

                if session_id:
                    await reload_team_skill_views_across_managers(session_id)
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

        if find_team_skill_rail(request_id, channel_id) is not None:
            return await self._handle_team_simplify_approval(
                request_id,
                answers,
                session_id,
                channel_id,
            )
        return await self._handle_governance_approval(request_id, answers, "simplify")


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
        parsed = _approval_chunk_from_event(event)
        if parsed is not None:
            questions = parsed.get("questions", [])
            return {
                "output": _format_approval_summary(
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

    # ------------------------------------------------------------------
    # Evolution version management (archives / rollback / rebuild)
    # ------------------------------------------------------------------

    def _get_disk_evolution_store(self):
        return evolution_version_ctl.get_disk_evolution_store(self._resolve_skill_dirs())

    def _should_auto_merge_evolved_skill(self, skill_name: str) -> bool:
        """Return True when per-skill selfEvolution resolves to ``auto``.

        Unlisted skills use ``default_auto_save=False`` → ``suggest`` (no auto merge).
        """
        name = str(skill_name or "").strip()
        if not name:
            return False
        action = resolve_skill_evolution_action(
            name,
            default_auto_save=False,
            skills_dirs=self._resolve_skill_dirs(),
        )
        return action == "auto"

    def _queue_auto_rebuild_skill(
        self,
        skill_name: str,
        *,
        source: str = AUTO_REBUILD_SOURCE_MANUAL,
        session_id: str = "",
        channel_id: str | None = None,
        request_id: str = "",
        push_metrics: bool | None = None,
    ) -> None:
        name = str(skill_name or "").strip()
        if not name:
            return
        if not self._should_auto_merge_evolved_skill(name):
            return
        # Keep the first queued delivery context; later sessions must not overwrite.
        if name in self._pending_auto_rebuild_jobs:
            return
        self._pending_auto_rebuild_jobs[name] = auto_rebuild_job(
            name,
            source=source,
            session_id=session_id,
            channel_id=channel_id,
            request_id=request_id,
            push_metrics=push_metrics,
        )

    def _take_pending_auto_rebuild_jobs(self) -> list[AutoRebuildJob]:
        pending = list(self._pending_auto_rebuild_jobs.values())
        self._pending_auto_rebuild_jobs.clear()
        return pending

    def _take_pending_auto_rebuild_skills(self) -> list[str]:
        """Compatibility drain used by tests; prefer ``_take_pending_auto_rebuild_jobs``."""
        return [job.skill_name for job in self._take_pending_auto_rebuild_jobs()]


    def _filter_unreported_generated_items(
        self,
        skill_name: str,
        items: list[dict[str, str]],
    ) -> list[dict[str, str]]:
        """Drop entry ids already pushed from this adapter (full-snapshot guard)."""
        fresh: list[dict[str, str]] = []
        for item in items:
            entry_id = str(item.get("id") or "").strip()
            if not entry_id:
                continue
            key = _generated_metric_id_key(skill_name, entry_id)
            if key in self._auto_evolution_generated_ids:
                continue
            self._auto_evolution_generated_ids.add(key)
            fresh.append(item)
        return fresh

    async def handle_skills_evolution_archives(self, params: dict) -> dict[str, Any]:
        """RPC: skills.evolution.archives — list rollback archive versions."""
        skill_name = evolution_version_ctl.safe_path_name(
            params.get("name") or params.get("skill_name"), "skill"
        )
        store = self._get_disk_evolution_store()
        if not store.skill_exists(skill_name):
            raise ValueError(f"未找到 Skill '{skill_name}'")
        subject = evolution_version_ctl.resolve_subject(store, skill_name)
        return {
            "name": skill_name,
            "versions": evolution_version_ctl.list_body_archive_versions(
                store,
                skill_name,
                subject_kind=str(subject.get("kind") or "skill"),
            ),
        }

    async def handle_skills_evolution_rollback(self, params: dict) -> dict[str, Any]:
        """RPC: skills.evolution.rollback — rollback skill via disk EvolutionStore."""
        skill_name = evolution_version_ctl.safe_path_name(
            params.get("name") or params.get("skill_name"), "skill"
        )
        raw_version = params.get("version")
        version = (
            str(raw_version).strip()
            if raw_version is not None and str(raw_version).strip()
            else None
        )
        skill_path = params.get("skill_path") or params.get("path")
        if skill_path:
            evolution_version_ctl.validate_rebuild_skill_path(
                str(skill_path),
                skill_name=skill_name,
            )
            skills_base = evolution_version_ctl.skills_root_from_skill_md_path(str(skill_path))
            store = evolution_version_ctl.get_disk_evolution_store(
                [skills_base] if skills_base else self._resolve_skill_dirs()
            )
        else:
            store = self._get_disk_evolution_store()

        result = await evolution_version_ctl.do_evolve_rollback(store, skill_name, version)
        if not result.get("ok"):
            raise ValueError(str(result.get("error") or "回滚失败"))
        if result.get("rolled_back"):
            payload = {
                "success": True,
                "name": result["name"],
                "version": result["version"],
                "rolled_back": True,
            }
            if result.get("warning"):
                payload["warning"] = result["warning"]
            return payload
        return {
            "success": True,
            "name": result["name"],
            "rolled_back": False,
            "versions": result.get("versions") or [],
        }

    async def handle_skills_evolution_rebuild(self, params: dict) -> dict[str, Any]:
        """RPC: skills.evolution.rebuild — merge evolution records into a new version."""
        return await self.generate_evolution_merge_version(params)

    async def generate_evolution_merge_version(
        self,
        params: dict | None = None,
        *,
        skill_name: str | None = None,
        stream_ctx: Any = None,
    ) -> dict[str, Any]:
        """Prepare → LLM rewrite → complete_rebuild (shared by RPC and auto merge)."""
        params = params if isinstance(params, dict) else {}
        name = skill_name or params.get("name") or params.get("skill_name")
        name = evolution_version_ctl.safe_path_name(name, "skill")
        record_ids = evolution_version_ctl.normalize_record_ids(params.get("record_ids"))
        user_intent = params.get("user_intent") or params.get("intent")
        if user_intent is not None:
            user_intent = str(user_intent).strip() or None
        min_score_raw = params.get("min_score", 0.5)
        try:
            min_score = float(min_score_raw)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"invalid min_score: {min_score_raw}") from exc

        skill_path = params.get("skill_path") or params.get("path")
        resolved_skill_md: str | None = None
        skills_dirs_param = params.get("skills_dirs")
        if isinstance(skills_dirs_param, (list, tuple)):
            store_dirs: list[str] | None = [
                str(item).strip() for item in skills_dirs_param if str(item).strip()
            ] or None
        elif skills_dirs_param is not None and str(skills_dirs_param).strip():
            store_dirs = [str(skills_dirs_param).strip()]
        else:
            store_dirs = None
        if skill_path:
            resolved_skill_md = evolution_version_ctl.validate_rebuild_skill_path(
                str(skill_path),
                skill_name=name,
            )
            # Use relay/control-plane skill_path root only (same as rollback).
            # Do not merge channel-local workspace skill dirs (often empty C: path).
            if store_dirs is None:
                skills_base = evolution_version_ctl.skills_root_from_skill_md_path(
                    resolved_skill_md
                )
                if skills_base:
                    store_dirs = [skills_base]

        logger.info(
            "[JiuWenSwarmDeepAdapter] skills.evolution.rebuild start: skill=%s "
            "record_ids=%s skill_path=%s",
            name,
            record_ids,
            resolved_skill_md,
        )

        ns_token, overlay_token, wk_token = self._bind_request_env_overlay()
        try:
            if self._model is None:
                await self.ensure_instance()
            store = (
                evolution_version_ctl.get_disk_evolution_store(store_dirs)
                if store_dirs is not None
                else self._get_disk_evolution_store()
            )
            prepared = await evolution_version_ctl.prepare_rebuild_followup(
                store,
                name,
                user_intent=user_intent,
                record_ids=record_ids,
                min_score=min_score,
                language=self._resolve_runtime_language(),
                llm=self._model,
                model=self._resolve_model_name(),
                skill_md_path=resolved_skill_md,
            )
            if not prepared.get("ok"):
                raise ValueError(str(prepared.get("error") or "rebuild prepare failed"))

            rebuild_context = prepared.get("rebuild_context") or {}
            skill_md_path = rebuild_context.get("skill_md_path") or resolved_skill_md
            if not skill_md_path:
                raise ValueError(f"Skill '{name}' 重建失败：缺少 skill_md_path。")
            before_fp = evolution_version_ctl.skill_md_fingerprint(skill_md_path)
            subject_kind = str(
                rebuild_context.get("subject_kind")
                or rebuild_context.get("kind")
                or "skill"
            )
            ctx_subject = rebuild_context.get("subject")
            if isinstance(ctx_subject, dict) and ctx_subject.get("name"):
                rewrite_subject: dict[str, Any] = dict(ctx_subject)
            else:
                rewrite_subject = {"kind": subject_kind, "name": name}
            rebuild_ok = await self._execute_merge_version_rewrite(
                skill_md_path=str(skill_md_path),
                rebuild_context=rebuild_context
                if isinstance(rebuild_context, dict)
                else {},
                subject=rewrite_subject,
                user_intent=user_intent,
                stream_ctx=stream_ctx,
            )
            after_fp = evolution_version_ctl.skill_md_fingerprint(skill_md_path)
            if rebuild_ok and before_fp is not None and after_fp == before_fp:
                rebuild_ok = False
                logger.warning(
                    "[JiuWenSwarmDeepAdapter] skills.evolution.rebuild rewrite left "
                    "SKILL.md unchanged: skill=%s path=%s",
                    name,
                    skill_md_path,
                )
            if not rebuild_ok:
                raise ValueError(f"Skill '{name}' 重建改写失败（SKILL.md 未更新）。")

            finalized = await evolution_version_ctl.finalize_rebuild_followup(
                store,
                rebuild_context,
                llm=self._model,
                model=self._resolve_model_name(),
                language=self._resolve_runtime_language(),
            )
            logger.info(
                "[JiuWenSwarmDeepAdapter] skills.evolution.rebuild done: skill=%s "
                "new_version=%s cleared=%s",
                name,
                finalized.get("new_version"),
                finalized.get("cleared"),
            )
            if not finalized.get("ok"):
                raise ValueError(
                    str(finalized.get("error") or f"Skill '{name}' 版本收尾失败")
                )
            return {
                "success": True,
                "name": name,
                "skill_path": skill_md_path,
                "archive_path": rebuild_context.get("archive_path"),
                "new_version": finalized.get("new_version"),
                "cleared": finalized.get("cleared"),
            }
        finally:
            self._reset_request_env_bindings(ns_token, overlay_token, wk_token)

    def _apply_rebuild_permission_trusted_dirs(self, skill_md_path: str | None) -> None:
        """Deprecated for direct-LLM rebuild; kept for compatibility with older tests.

        Agent-path write_file previously needed trusted_dirs. Direct LLM rebuild
        writes via ``Path.write_text`` and does not call this.
        """
        permission_rail = getattr(self, "_permission_rail", None)
        setter = getattr(permission_rail, "set_trusted_dirs", None)
        extra = evolution_version_ctl.extra_trusted_dirs_for_skill_md(skill_md_path)
        if permission_rail is None or not callable(setter):
            return
        existing: list[str] = []
        static_cfg = getattr(permission_rail, "_static_config", None) or {}
        runtime = static_cfg.get("runtime") if isinstance(static_cfg, dict) else None
        for item in (runtime.get("trusted_dirs") if isinstance(runtime, dict) else None) or []:
            text = str(item).strip()
            if text:
                existing.append(text)
        try:
            setter(merge_shared_skills_trusted_dirs(existing + extra))
        except Exception:
            logger.debug(
                "[JiuWenSwarmDeepAdapter] rebuild permission trusted_dirs seed failed",
                exc_info=True,
            )


    async def _execute_merge_version_rewrite(
        self,
        prompt: str | None = None,
        *,
        skill_md_path: str | None = None,
        rebuild_context: dict[str, Any] | None = None,
        subject: dict[str, Any] | None = None,
        user_intent: str | None = None,
        stream_ctx: Any = None,
    ) -> bool:
        """Rewrite SKILL.md via direct LLM invoke + Path.write_text (no agent)."""
        _ = prompt
        _ = stream_ctx
        if self._model is None:
            logger.warning(
                "[JiuWenSwarmDeepAdapter] merge-version rewrite skipped: no model"
            )
            return False
        path_text = str(skill_md_path or "").strip()
        if not path_text:
            logger.warning(
                "[JiuWenSwarmDeepAdapter] merge-version rewrite skipped: empty skill_md_path"
            )
            return False
        path = Path(path_text)
        try:
            old_body = path.read_text(encoding="utf-8")
        except OSError as exc:
            logger.warning(
                "[JiuWenSwarmDeepAdapter] merge-version rewrite read failed: %s",
                exc,
            )
            return False

        from openjiuwen.core.foundation.llm.schema.message import (
            SystemMessage,
            UserMessage,
        )
        from openjiuwen.harness.rails.evolution.commands import (
            build_rebuild_llm_direct_prompt,
        )

        ctx = rebuild_context if isinstance(rebuild_context, dict) else {}
        subject_payload = subject if isinstance(subject, dict) else {}
        if not subject_payload.get("name"):
            subject_payload = {
                "kind": str(subject_payload.get("kind") or "skill"),
                "name": path.parent.name or "skill",
            }
        system_prompt, user_prompt = build_rebuild_llm_direct_prompt(
            subject=subject_payload,
            current_skill_md=old_body,
            user_intent=user_intent,
            rebuild_context=ctx,
            language=self._resolve_runtime_language(),
        )
        try:
            result = await self._model.invoke(
                [
                    SystemMessage(content=system_prompt),
                    UserMessage(content=user_prompt),
                ],
                temperature=0,
                request_purpose="rewrite",
            )
            content = _strip_skill_md_fence(
                getattr(result, "content", None) or ""
            )
            if not content:
                logger.warning(
                    "[JiuWenSwarmDeepAdapter] merge-version rewrite empty model content"
                )
                return False
            if "---" not in content[:200]:
                logger.warning(
                    "[JiuWenSwarmDeepAdapter] merge-version rewrite missing frontmatter"
                )
                return False
            path.write_text(content, encoding="utf-8")
            return True
        except Exception as exc:
            logger.warning(
                "[JiuWenSwarmDeepAdapter] merge-version rewrite failed: %s", exc
            )
            return False

    def _schedule_pending_auto_rebuild(self, request_id: str | None = None) -> None:
        """Fire-and-forget version merge for skills queued after experience persist."""
        if not self._pending_auto_rebuild_jobs:
            return
        existing = self._auto_rebuild_task
        if existing is not None and not existing.done():
            # In-flight runner drains pending under the lock (and re-checks after).
            return
        rid = str(request_id or "auto-rebuild").strip() or "auto-rebuild"
        self._auto_rebuild_task = asyncio.create_task(
            self._run_auto_rebuild_skills_detached(request_id=rid),
            name=f"auto-rebuild-{rid}",
        )

    async def _skill_has_live_evolution_records(self, skill_name: str) -> bool:
        """Return True when disk evolutions.json has at least one live entry."""
        try:
            store = self._get_disk_evolution_store()
            subject = evolution_version_ctl.resolve_subject(store, skill_name)
            evo_log = await store.load_full_evolution_log(
                skill_name,
                subject_kind=str(subject.get("kind") or "skill") or None,
            )
        except Exception as exc:
            logger.warning(
                "[JiuWenSwarmDeepAdapter] could not inspect live evolutions for "
                "skill=%s: %s",
                skill_name,
                exc,
            )
            # Fail open: let generate_evolution_merge_version decide.
            return True
        entries = getattr(evo_log, "entries", None) or []
        return bool(entries)


    async def _run_auto_rebuild_skills_detached(self, *, request_id: str | None = None) -> None:
        """Background auto version merge gated by per-skill selfEvolution=auto."""
        try:
            async with self._auto_rebuild_lock:
                while True:
                    jobs = self._take_pending_auto_rebuild_jobs()
                    if not jobs:
                        break
                    for job in jobs:
                        skill_name = job.skill_name
                        job_request_id = job.request_id or request_id
                        if not self._should_auto_merge_evolved_skill(skill_name):
                            logger.info(
                                "[JiuWenSwarmDeepAdapter] skip auto rebuild: request_id=%s "
                                "skill=%s reason=selfEvolution_not_auto",
                                job_request_id,
                                skill_name,
                            )
                            continue
                        if not await self._skill_has_live_evolution_records(skill_name):
                            logger.info(
                                "[JiuWenSwarmDeepAdapter] skip auto rebuild: request_id=%s "
                                "skill=%s reason=no_evolution_records",
                                job_request_id,
                                skill_name,
                            )
                            continue
                        try:
                            result = await self.generate_evolution_merge_version(
                                skill_name=skill_name
                            )
                            new_version = ""
                            success = False
                            if isinstance(result, dict):
                                success = bool(result.get("success"))
                                new_version = str(result.get("new_version") or "").strip()
                            if success and new_version:
                                await _push_auto_rebuild_published_metric(
                                    job,
                                    version=new_version,
                                    request_id=job_request_id,
                                )
                        except Exception as exc:
                            logger.warning(
                                "[JiuWenSwarmDeepAdapter] auto rebuild failed: "
                                "request_id=%s skill=%s error=%s",
                                job_request_id,
                                skill_name,
                                exc,
                            )
        finally:
            # Close race: skills queued after last empty take while this task was
            # still marked running (coalesced schedule). Re-arm if needed.
            if self._pending_auto_rebuild_jobs:
                self._schedule_pending_auto_rebuild(request_id)


    async def _ensure_evolution_rail_for_slash(self, mode: str) -> str | None:
        """Check evolution availability for slash commands; lazily init rail if needed.

        Returns None when the rail is (or becomes) available, or an error message string.
        """
        # 合并后演进能力在 agent 模式可用（兼容历史 agent.plan token）。
        if mode not in ("agent", "agent.plan"):
            display_mode = str(mode or "当前").strip() or "当前"
            return f"{display_mode} 模式下演进功能不可用。"
        if not get_evolution_enabled(self._config_cache):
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

        slash_dirs = self._resolve_skill_dirs()
        slash_result = await handle_evolution_slash_command(
            stripped,
            EvolutionSlashContext(
                mode=mode,
                session_id=session_id,
                skills_dir=slash_dirs[0] if slash_dirs else str(get_agent_skills_dir()),
                evolution_enabled=get_evolution_enabled(self._config_cache),
                language=self._resolve_runtime_language(),
            ),
        )
        if slash_result is not None:
            if str(slash_result.get("action") or "").strip() == "run_rebuild_inline":
                slash_result = await self._execute_slash_rebuild_request(
                    slash_result,
                    skills_dirs=slash_dirs or None,
                )
            return evolution_slash_result(
                evolution_slash_command_name(stripped),
                slash_result,
                warning_phrases=REGULAR_EVOLUTION_SLASH_WARNING_PHRASES,
            )

        return None

    async def _execute_slash_rebuild_request(
        self,
        slash_result: dict[str, Any],
        *,
        skills_dirs: list[str] | None = None,
    ) -> dict[str, Any]:
        """Run shared rebuild pipeline for `/evolve_rebuild` (not a followup turn)."""
        skill_name = str(slash_result.get("skill_name") or "").strip()
        user_intent = slash_result.get("user_intent")
        if user_intent is not None:
            user_intent = str(user_intent).strip() or None
        params: dict[str, Any] = {"name": skill_name}
        if user_intent is not None:
            params["user_intent"] = user_intent
        if skills_dirs:
            params["skills_dirs"] = list(skills_dirs)
        try:
            merge = await self.generate_evolution_merge_version(params)
        except Exception as exc:
            logger.warning(
                "[JiuWenSwarmDeepAdapter] /evolve_rebuild failed: skill=%s error=%s",
                skill_name,
                exc,
            )
            return {
                "result_type": "error",
                "output": str(exc) or f"Skill '{skill_name}' 重建失败。",
            }
        new_version = merge.get("new_version")
        version_text = f"`{new_version}`" if new_version else "新版本"
        return {
            "result_type": "answer",
            "output": (
                f"Skill '{skill_name}' 已采纳演进经验并生成版本 {version_text}。"
            ),
            "new_version": new_version,
            "name": skill_name,
            "cleared": merge.get("cleared"),
        }

    # Goal capability adapter -------------------------------------------------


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
        request: AgentRequest | None = None,
    ) -> dict[str, Any] | None:
        """Map JiuwenSwarm protocol fields to the independent Goal methods."""
        if not self._is_session_scoped_adapter:
            session_adapter = await self._get_or_create_session_adapter(
                session_id, request=request
            )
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
                goal_payload = _goal_record_payload(goal)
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
                    goal_payload = _goal_record_payload(before)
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
                        "goal": _goal_record_payload(before),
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
                    "cleared_goal": _goal_record_payload(removed),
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
                    "existing_goal": _goal_record_payload(exc.goal),
                    "requested_objective": objective,
                }
            return {
                "result_type": "goal_error",
                "action": normalized_action,
                "error_code": exc.code,
                "error": str(exc),
                "goal": _goal_record_payload(exc.goal),
            }

        goal_payload = _goal_record_payload(goal)
        active = goal is not None and goal.status is GoalStatus.ACTIVE
        return {
            "result_type": "goal_stream"
            if normalized_action in {"set", "resume"} and active
            else "goal_control",
            "action": normalized_action,
            "goal": goal_payload,
            "output": _format_goal_control_message(normalized_action, goal_payload),
        }

    async def handle_goal_command_structured(
        self,
        request: AgentRequest,
        *,
        session_id: str | None = None,
    ) -> dict[str, Any] | None:
        """Structured ``command.goal`` endpoint（业务字段取自 ``request.params``）。"""
        raw = request.params if isinstance(request.params, dict) else {}
        objective = raw.get("objective")
        sid = (
            str(session_id).strip()
            if isinstance(session_id, str) and session_id.strip()
            else (request.session_id or "default")
        )
        return await self._dispatch_goal_control(
            action=str(raw.get("action", "get")),
            objective=objective if isinstance(objective, str) else None,
            overwrite_confirmed=bool(raw.get("overwrite_confirmed", False)),
            token_budget=raw.get("token_budget"),
            max_attempts=raw.get("max_attempts"),
            session_id=sid,
            request=request,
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

    async def read_todo_snapshot(
        self, session_id: str, *, request: AgentRequest | None = None,
    ) -> tuple[TodoSnapshot, str | None] | None:
        """返回所属后端快照和同会话代际标记，不以宿主同名文件替代。"""
        from jiuwenswarm.common.utils import is_valid_session_id

        if not is_valid_session_id(session_id):
            return None
        try:
            adapter = await self._get_or_create_session_adapter(session_id, request=request)
            tool = adapter.get_todo_modify_tool(session_id)
            if tool is None:
                return None
            instance = getattr(adapter, "_instance", None)
            session = getattr(instance, "_interaction_session", None)
            generation_token = None
            if session is not None:
                try:
                    generation_token = get_todo_generation_token(session)
                except Exception:
                    logger.debug("[history.get] Todo generation unavailable: session_id=%s", session_id, exc_info=True)
            items = await tool.read_todos(session_id)
            snapshot = getattr(items, "snapshot", None)
            if snapshot is None or not snapshot.exists:
                return None
            if not snapshot.read_authoritative or snapshot.read_only_backend:
                return None
            return snapshot, generation_token
        finally:
            await self._evict_idle_session_adapters()

    def get_todo_modify_tool(self, session_id: str) -> TodoModifyTool | None:
        """取得所属会话的 Todo 引擎，保留各模式的选择逻辑。"""
        return self._get_todo_modify_tool(session_id)

    def _get_todo_modify_tool(self, session_id: str) -> TodoModifyTool | None:
        """Return a session-scoped TodoModifyTool, or None if DeepAgent unavailable.

        从 ability_manager 取已注册的 todo_modify 工具；取不到则按 deep_config
        构造一个临时 TodoModifyTool。供中断恢复 / stale todo 清理复用。
        """
        if self._instance is None:
            return None

        modify_tool: TodoModifyTool | None = None
        ability_manager = getattr(self._instance, "ability_manager", None)
        if ability_manager is not None:
            try:
                tool_card = ability_manager.get("todo_modify")
                registered_tool = Runner.resource_mgr.get_tool(tool_card.id)
                if registered_tool is not None:
                    modify_tool = registered_tool
            except Exception:
                pass

        if modify_tool is None:
            deep_config = self._instance.deep_config
            modify_tool = TodoModifyTool(
                operation=deep_config.sys_operation,
                workspace=str(deep_config.workspace.get_node_path(WorkspaceNode.TODO)),
                language=self._resolve_runtime_language(),
            )

        return modify_tool

    async def _cancel_pending_todos(self, session_id: str) -> list[dict] | None:
        """将未完成的 todo 项标记为 cancelled.

        Returns:
            更新后的 todo 列表（前端格式），用于附加到 interrupt_result 事件通知前端刷新。
            如果没有 todo 或操作失败，返回 None。
        """
        if self._instance is None:
            return None

        modify_tool = self._get_todo_modify_tool(session_id)

        try:
            todos = await modify_tool.load_todos(session_id)
            if not todos:
                return None

            _done_statuses = {
                TodoStatus.COMPLETED.value,
                TodoStatus.CANCELLED.value,
            }

            ids_to_cancel = []
            for todo in todos:
                if todo.status.value not in _done_statuses:
                    ids_to_cancel.append(todo.id)

            if ids_to_cancel:
                await modify_tool._cancel_todos(session_id, ids_to_cancel, todos)  # pylint: disable=protected-access
                logger.info(
                    "[JiuWenSwarmDeepAdapter] 已将 session %s 的未完成任务标记为 cancelled",
                    session_id,
                )

            # 重新加载并返回前端格式的 todo 列表
            updated_todos = await modify_tool.load_todos(session_id)
            if updated_todos and self._stream_event_rail is not None:
                return self._stream_event_rail._format_todos_for_frontend(updated_todos)
            return None
        except Exception as exc:
            logger.warning("[JiuWenSwarmDeepAdapter] 标记 todo cancelled 失败: %s", exc)
            return None

    def _active_deepresearch_session(self, session_id: str) -> Any | None:
        """Return the already-bound product session only for an exact id match."""
        if not isinstance(session_id, str) or not session_id:
            return None
        instance = getattr(self, "_instance", None)
        session = getattr(instance, "_interaction_session", None)
        get_session_id = getattr(session, "get_session_id", None)
        if session is None or not callable(get_session_id):
            return None
        try:
            active_session_id = get_session_id()
        except Exception:  # noqa: BLE001
            return None
        if not isinstance(active_session_id, str) or active_session_id != session_id:
            return None
        return session

    async def _load_deepresearch_rewrite_html_target(
        self,
        session_id: str,
    ) -> RewriteHtmlTarget | None:
        """Restore the trusted HTML target from the active product session."""
        session = self._active_deepresearch_session(session_id)
        if session is None:
            return None
        try:
            return target_from_state(
                session.get_state(PENDING_HTML_EXPORT_STATE_KEY)
            )
        except Exception as exc:  # noqa: BLE001
            logger.error(
                "[DeepResearchRewriteHtmlFollowup] restore target failed "
                "session_id=%s error_type=%s",
                session_id,
                type(exc).__name__,
            )
            return None

    async def _try_deepresearch_rewrite_html_followup(
        self,
        query: object,
        session_id: str,
    ) -> RewriteHtmlFollowupResult | None:
        """Handle an explicit HTML follow-up without routing through the model."""
        if not is_html_followup_request(query):
            return None

        target = await self._load_deepresearch_rewrite_html_target(session_id)
        if target is None:
            return RewriteHtmlFollowupResult(
                status="error",
                error_code="TARGET_UNAVAILABLE",
                message=(
                    "未找到可生成 HTML 的已完成改写版本。"
                    "建议先继续改写并生成新的 Markdown 版本，再生成 HTML。"
                ),
            )

        from jiuwenswarm.agents.harness.common.tools.deepresearch import rewrite_tools

        try:
            raw_result = await rewrite_tools.deepresearch_generate_rewrite_html._func(  # pylint: disable=protected-access
                report_path=target.report_path,
                revision_id=target.revision_id,
            )
        except Exception as exc:  # noqa: BLE001
            logger.error(
                "[DeepResearchRewriteHtmlFollowup] HTML tool failed "
                "session_id=%s error_type=%s",
                session_id,
                type(exc).__name__,
            )
            raw_result = None
        return decode_html_tool_result(raw_result)

    async def _run_deepresearch_rewrite_html_transaction(
        self,
        query: object,
        *,
        session_id: str,
    ) -> RewriteHtmlFollowupResult | None:
        """Linearize trusted-target loading and HTML generation with Core work."""
        if self._deepresearch_rewrite_tx_uncertain:
            return None
        instance = getattr(self, "_instance", None)
        send_lock = getattr(instance, "_interaction_send_lock", None)
        control_lock = getattr(instance, "_interaction_control_lock", None)
        keep_open = getattr(instance, "_should_keep_interaction_open_locked", None)
        if send_lock is None or control_lock is None or not callable(keep_open):
            return None
        async with send_lock:
            async with control_lock:
                if keep_open():
                    return None
                return await self._try_deepresearch_rewrite_html_followup(
                    query,
                    session_id,
                )

    async def _try_deepresearch_rewrite_fast_path(
        self,
        query: object,
    ) -> RewriteFastPathResult | None:
        from jiuwenswarm.agents.harness.common.tools.deepresearch import rewrite_tools
        from jiuwenswarm.common.thinking.adapter import adapt_thinking
        from jiuwenswarm.common.thinking.types import thaw_llm_call_kwargs

        model_call_kwargs = thaw_llm_call_kwargs(
            adapt_thinking("off", model=self._model).llm_call_kwargs
        )
        return await run_rewrite_fast_path(
            query,
            model_invoke=self._model.invoke,
            prepare_invoke=rewrite_tools.deepresearch_prepare_rewrite._func,  # pylint: disable=protected-access
            commit_invoke=rewrite_tools.deepresearch_commit_rewrite._func,  # pylint: disable=protected-access
            model_call_kwargs=model_call_kwargs,
        )


    def _decode_deepresearch_rewrite_replays(
        self,
        value: object,
    ) -> list[tuple[str, str, RewriteFastPathResult, dict[str, object]]]:
        try:
            encoded_state = json.dumps(
                value,
                ensure_ascii=False,
                separators=(",", ":"),
            ).encode("utf-8")
        except (RecursionError, TypeError, ValueError):
            return []
        invalid_state = (
            len(encoded_state) > _DEEPRESEARCH_REWRITE_REPLAY_MAX_BYTES
            or not isinstance(value, dict)
            or set(value) != {"schema_version", "entries"}
            or value.get("schema_version")
            != _DEEPRESEARCH_REWRITE_REPLAY_SCHEMA_VERSION
        )
        if invalid_state:
            return []
        raw_entries = value.get("entries")
        if (
            not isinstance(raw_entries, list)
            or len(raw_entries) > _DEEPRESEARCH_REWRITE_REPLAY_MAX_ENTRIES
        ):
            return []
        decoded = []
        seen_request_ids = set()
        for entry in raw_entries:
            if not isinstance(entry, dict) or set(entry) != {
                "request_id",
                "query_sha256",
                "terminal_kind",
                "action",
                "target",
            }:
                return []
            request_id = entry.get("request_id")
            query_sha256 = entry.get("query_sha256")
            terminal_kind = entry.get("terminal_kind")
            action = entry.get("action")
            raw_target = entry.get("target")
            target = target_from_state(raw_target)
            invalid_entry = (
                not _valid_deepresearch_rewrite_request_id(request_id)
                or not isinstance(query_sha256, str)
                or len(query_sha256) != 64
                or any(character not in "0123456789abcdef" for character in query_sha256)
                or request_id in seen_request_ids
                or terminal_kind not in _DEEPRESEARCH_REWRITE_REPLAY_TERMINAL_KINDS
                or (
                    action not in {"polish", "expand", "shorten"}
                    and not (terminal_kind == "publish_uncertain" and action is None)
                )
                or target is None
                or len(target.report_path.encode("utf-8"))
                > _DEEPRESEARCH_REWRITE_REPLAY_PATH_MAX_BYTES
            )
            if invalid_entry:
                return []
            commit_result = {
                "status": "completed",
                "report_delivered": terminal_kind == "success",
                "report_path": target.report_path,
                "revision_id": target.revision_id,
            }
            delivery_failed = terminal_kind == "report_delivery_failed"
            publish_uncertain = terminal_kind == "publish_uncertain"
            decoded.append(
                (
                    request_id,
                    query_sha256,
                    RewriteFastPathResult(
                        recognized=True,
                        status="error" if publish_uncertain else "completed",
                        action=action,
                        error_code=(
                            "PUBLISH_STATE_UNCERTAIN"
                            if publish_uncertain
                            else (
                                "REPORT_DELIVERY_FAILED" if delivery_failed else None
                            )
                        ),
                        message=(
                            _DEEPRESEARCH_REWRITE_PUBLISH_UNCERTAIN_MESSAGE
                            if publish_uncertain
                            else (
                                _DEEPRESEARCH_REWRITE_DELIVERY_FAILURE_MESSAGE
                                if delivery_failed
                                else _DEEPRESEARCH_REWRITE_SUCCESS_MESSAGE
                            )
                        ),
                        usage_metadata=None,
                        prepare_ms=0.0,
                        model_ms=0.0,
                        commit_ms=0.0,
                        total_ms=0.0,
                        model_calls=0,
                        model_output_adjustments=(),
                        model_output_error_reason=None,
                        commit_result=commit_result,
                    ),
                    target.to_state(),
                )
            )
            seen_request_ids.add(request_id)
        return decoded

    def _encode_deepresearch_rewrite_replay_entry(
        self,
        request_id: str,
        query_sha256: str,
        result: RewriteFastPathResult,
        target: RewriteHtmlTarget,
    ) -> dict[str, object]:
        return {
            "request_id": request_id,
            "query_sha256": query_sha256,
            "terminal_kind": _deepresearch_rewrite_terminal_kind(result),
            "action": result.action,
            "target": target.to_state(),
        }


    def _load_deepresearch_rewrite_replay(
        self,
        session_id: str,
        request_id: str,
        query_sha256: str,
    ) -> tuple[bool, RewriteFastPathResult | None]:
        session = self._active_deepresearch_session(session_id)
        if session is None:
            return False, None
        try:
            state = session.get_state(_DEEPRESEARCH_REWRITE_REPLAY_STATE_KEY)
            current_target = target_from_state(
                session.get_state(PENDING_HTML_EXPORT_STATE_KEY)
            )
        except Exception:  # noqa: BLE001
            return True, None
        decoded_replays = self._decode_deepresearch_rewrite_replays(state)
        if not decoded_replays and state is not None:
            is_empty_state = (
                isinstance(state, dict)
                and set(state) == {"schema_version", "entries"}
                and state.get("schema_version")
                == _DEEPRESEARCH_REWRITE_REPLAY_SCHEMA_VERSION
                and state.get("entries") == []
            )
            if not is_empty_state:
                return True, None
        for saved_request_id, saved_query_sha256, result, saved_target in decoded_replays:
            if saved_request_id == request_id:
                if (
                    saved_query_sha256 != query_sha256
                    or current_target is None
                    or saved_target != current_target.to_state()
                ):
                    return True, None
                return True, result
        return False, None

    async def _run_deepresearch_rewrite_fast_path_transaction(
        self,
        query: object,
        *,
        session_id: str,
        request_id: str,
    ) -> RewriteFastPathResult | None:
        """Linearize the irreversible rewrite and its conversation checkpoint."""
        if (
            not _valid_deepresearch_rewrite_request_id(request_id)
            or self._deepresearch_rewrite_tx_uncertain
        ):
            return None
        instance = getattr(self, "_instance", None)
        send_lock = getattr(instance, "_interaction_send_lock", None)
        control_lock = getattr(instance, "_interaction_control_lock", None)
        keep_open = getattr(instance, "_should_keep_interaction_open_locked", None)
        if send_lock is None or control_lock is None or not callable(keep_open):
            return None

        async with send_lock:
            async with control_lock:
                if keep_open():
                    return None
                if not isinstance(query, str):
                    return None
                try:
                    query_sha256 = hashlib.sha256(
                        query.encode("utf-8")
                    ).hexdigest()
                except UnicodeEncodeError:
                    return None
                replay_found, replay = self._load_deepresearch_rewrite_replay(
                    session_id,
                    request_id,
                    query_sha256,
                )
                if replay_found:
                    return replay or _deepresearch_rewrite_replay_conflict()
                from jiuwenswarm.agents.harness.common.tools.deepresearch import (
                    rewrite_tools,
                )

                published = False
                published_target = None

                def mark_published(publish_result: dict[str, object]) -> None:
                    nonlocal published, published_target
                    published = True
                    published_target = target_from_commit_result(
                        {
                            "status": "completed",
                            "report_path": publish_result.get("report_path"),
                            "revision_id": publish_result.get("revision_id"),
                        }
                    )

                observe_rewrite_publish = getattr(
                    rewrite_tools, "_observe_rewrite_publish"
                )
                with observe_rewrite_publish(mark_published):
                    fast_path_task = asyncio.create_task(
                        self._try_deepresearch_rewrite_fast_path(query)
                    )
                consumer_cancellation: asyncio.CancelledError | None = None
                task_failure: BaseException | None = None
                result = None
                try:
                    result = await asyncio.shield(fast_path_task)
                except asyncio.CancelledError as exc:
                    current_task = asyncio.current_task()
                    inner_task_cancelled = (
                        fast_path_task.done()
                        and fast_path_task.cancelled()
                        and current_task is not None
                        and current_task.cancelling() == 0
                    )
                    if inner_task_cancelled:
                        fast_path_task.result()
                    consumer_cancellation = exc
                    published_when_cancelled = published
                    if not published_when_cancelled:
                        fast_path_task.cancel()
                    while not fast_path_task.done():
                        try:
                            await asyncio.shield(fast_path_task)
                        except asyncio.CancelledError as repeated_exc:
                            if consumer_cancellation is None:
                                consumer_cancellation = repeated_exc
                        except Exception as inner_exc:  # noqa: BLE001
                            task_failure = inner_exc
                            break
                    if task_failure is None:
                        if fast_path_task.cancelled():
                            task_failure = asyncio.CancelledError()
                        else:
                            try:
                                result = fast_path_task.result()
                            except asyncio.CancelledError as inner_exc:
                                task_failure = inner_exc
                            except Exception as inner_exc:  # noqa: BLE001
                                task_failure = inner_exc
                    if not published_when_cancelled and not published:
                        raise consumer_cancellation from None
                except Exception as exc:  # noqa: BLE001
                    if not published:
                        raise
                    task_failure = exc

                if published:
                    result_target = (
                        target_from_commit_result(result.commit_result)
                        if isinstance(result, RewriteFastPathResult)
                        else None
                    )
                    invalid_published_result = (
                        task_failure is not None
                        or
                        not isinstance(result, RewriteFastPathResult)
                        or result.status != "completed"
                        or published_target is None
                        or result_target != published_target
                    )
                    if invalid_published_result:
                        if task_failure is not None:
                            logger.error(
                                "[DeepResearchRewriteFastPath] post-publish runner "
                                "failed session_id=%s error_type=%s",
                                session_id,
                                type(task_failure).__name__,
                            )
                        result = _deepresearch_rewrite_publish_uncertain(
                            published_target
                        )
                        if published_target is None:
                            self._deepresearch_rewrite_tx_uncertain = True
                            if consumer_cancellation is not None:
                                raise consumer_cancellation
                            return result
                elif task_failure is not None:
                    if consumer_cancellation is not None:
                        raise consumer_cancellation
                    raise task_failure
                if result is None or result.status != "completed":
                    if not (
                        isinstance(result, RewriteFastPathResult)
                        and result.error_code == "PUBLISH_STATE_UNCERTAIN"
                    ):
                        return result
                persistence_task = asyncio.create_task(
                    self._persist_deepresearch_rewrite_fast_path_turn(
                        session_id=session_id,
                        request_id=request_id,
                        query_sha256=query_sha256,
                        query=query,
                        result=result,
                    )
                )
                while True:
                    try:
                        persisted = await asyncio.shield(persistence_task)
                        break
                    except asyncio.CancelledError as exc:
                        if consumer_cancellation is None:
                            consumer_cancellation = exc
                        if persistence_task.done():
                            if persistence_task.cancelled():
                                self._deepresearch_rewrite_tx_uncertain = True
                                raise exc
                            persisted = persistence_task.result()
                            break
                if (
                    not persisted
                    and result.error_code == "PUBLISH_STATE_UNCERTAIN"
                ):
                    self._deepresearch_rewrite_tx_uncertain = True
                if consumer_cancellation is not None:
                    raise consumer_cancellation
                if persisted:
                    return result
                return replace(
                    result,
                    error_code="CONTEXT_PERSIST_FAILED",
                    message=(
                        "改写版本已生成，但无法保存到当前会话上下文。"
                        "请刷新会话后再继续操作。"
                    ),
                )

    async def _persist_deepresearch_rewrite_fast_path_turn(
        self,
        *,
        session_id: str,
        request_id: str | None = None,
        query_sha256: str | None = None,
        query: object,
        result: RewriteFastPathResult,
    ) -> bool:
        """Persist a fast rewrite as one valid tool-call conversation turn."""
        if not isinstance(query, str):
            return False

        terminal_kind = _deepresearch_rewrite_terminal_kind(result)
        html_target = target_from_commit_result(result.commit_result)
        if terminal_kind is None or html_target is None:
            return False
        replay_request_id = (
            request_id
            if _valid_deepresearch_rewrite_request_id(request_id)
            and (
                terminal_kind == "report_delivery_failed"
                or terminal_kind == "publish_uncertain"
                or result.error_code is None
            )
            else None
        )
        session = self._active_deepresearch_session(session_id)
        instance = getattr(self, "_instance", None)
        react_agent = getattr(instance, "react_agent", None)
        init_context = getattr(react_agent, "_init_context", None)
        context_engine = getattr(react_agent, "context_engine", None)
        if (
            session is None
            or not callable(init_context)
            or context_engine is None
        ):
            return False

        context = None
        context_messages_before = None
        owned_messages = ()
        previous_target = None
        previous_replay_state = None
        messages_added = False
        state_updated = False

        async def rollback() -> bool:
            restored = True
            if messages_added and context is not None:
                try:
                    current_messages = context.get_messages()
                    before_count = len(context_messages_before)
                    owned_tail = current_messages[before_count:]
                    if (
                        current_messages[:before_count] != context_messages_before
                        or len(owned_tail) > len(owned_messages)
                        or any(
                            actual != expected
                            for actual, expected in zip(owned_tail, owned_messages)
                        )
                    ):
                        raise RuntimeError("context ownership cannot be proven")
                    if owned_tail:
                        context.pop_messages(len(owned_tail), with_history=True)
                    if context.get_messages() != context_messages_before:
                        raise RuntimeError("context rollback cannot be proven")
                except Exception as rollback_exc:  # noqa: BLE001
                    logger.warning(
                        "[DeepResearchRewriteFastPath] message rollback failed "
                        "session_id=%s error_type=%s",
                        session_id,
                        type(rollback_exc).__name__,
                    )
                    restored = False
            if state_updated:
                try:
                    restored_state = {
                        PENDING_HTML_EXPORT_STATE_KEY: previous_target,
                    }
                    if replay_request_id is not None:
                        restored_state[_DEEPRESEARCH_REWRITE_REPLAY_STATE_KEY] = (
                            previous_replay_state
                        )
                    session.update_state(restored_state)
                except Exception as rollback_exc:  # noqa: BLE001
                    logger.warning(
                        "[DeepResearchRewriteFastPath] state rollback failed "
                        "session_id=%s error_type=%s",
                        session_id,
                        type(rollback_exc).__name__,
                    )
                    restored = False
            if messages_added or state_updated:
                try:
                    restored_context_states = await context_engine.save_contexts(session)
                    if (
                        not isinstance(restored_context_states, dict)
                        or session.get_state("context") != restored_context_states
                    ):
                        raise RuntimeError(
                            "context rollback local state was incomplete"
                        )
                except asyncio.CancelledError as rollback_exc:
                    logger.warning(
                        "[DeepResearchRewriteFastPath] context rollback save "
                        "cancelled session_id=%s error_type=%s",
                        session_id,
                        type(rollback_exc).__name__,
                    )
                    restored = False
                except Exception as rollback_exc:  # noqa: BLE001
                    logger.warning(
                        "[DeepResearchRewriteFastPath] context rollback save failed "
                        "session_id=%s error_type=%s",
                        session_id,
                        type(rollback_exc).__name__,
                    )
                    restored = False
                try:
                    await session.commit()
                except asyncio.CancelledError as rollback_exc:
                    logger.warning(
                        "[DeepResearchRewriteFastPath] checkpoint rollback commit "
                        "cancelled session_id=%s error_type=%s",
                        session_id,
                        type(rollback_exc).__name__,
                    )
                    restored = False
                except Exception as rollback_exc:  # noqa: BLE001
                    logger.warning(
                        "[DeepResearchRewriteFastPath] checkpoint rollback commit "
                        "failed "
                        "session_id=%s error_type=%s",
                        session_id,
                        type(rollback_exc).__name__,
                    )
                    restored = False
            if not restored:
                self._deepresearch_rewrite_tx_uncertain = True
            return restored

        try:
            previous_target = session.get_state(PENDING_HTML_EXPORT_STATE_KEY)
            if replay_request_id is not None:
                if not isinstance(query_sha256, str):
                    return False
                previous_replay_state = session.get_state(
                    _DEEPRESEARCH_REWRITE_REPLAY_STATE_KEY
                )
            next_state = {
                PENDING_HTML_EXPORT_STATE_KEY: html_target.to_state(),
            }
            if replay_request_id is not None:
                existing_entries = self._decode_deepresearch_rewrite_replays(
                    previous_replay_state
                )
                encoded_entries = []
                for (
                    saved_request_id,
                    saved_query_sha256,
                    saved_result,
                    saved_target,
                ) in existing_entries:
                    if saved_request_id == replay_request_id:
                        continue
                    encoded_entries.append(
                        self._encode_deepresearch_rewrite_replay_entry(
                            saved_request_id,
                            saved_query_sha256,
                            saved_result,
                            RewriteHtmlTarget(
                                report_path=saved_target["report_path"],
                                revision_id=saved_target["revision_id"],
                            ),
                        )
                    )
                encoded_entries.append(
                    self._encode_deepresearch_rewrite_replay_entry(
                        replay_request_id,
                        query_sha256,
                        result,
                        html_target,
                    )
                )
                replay_state = {
                    "schema_version": _DEEPRESEARCH_REWRITE_REPLAY_SCHEMA_VERSION,
                    "entries": encoded_entries[
                        -_DEEPRESEARCH_REWRITE_REPLAY_MAX_ENTRIES:
                    ],
                }
                decoded_entries = self._decode_deepresearch_rewrite_replays(
                    replay_state
                )
                expected_request_ids = [
                    entry["request_id"] for entry in replay_state["entries"]
                ]
                if [entry[0] for entry in decoded_entries] != expected_request_ids:
                    return False
                next_state[_DEEPRESEARCH_REWRITE_REPLAY_STATE_KEY] = replay_state
            context = await init_context(session)
            context_messages_before = list(context.get_messages())
            tool_call_id = f"rewrite-fast-path-{uuid.uuid4().hex}"

            from openjiuwen.core.foundation.llm import (
                AssistantMessage,
                ToolMessage,
                UserMessage,
            )
            from openjiuwen.core.foundation.llm.schema.tool_call import ToolCall

            tool_call = ToolCall(
                id=tool_call_id,
                type="function",
                name="deepresearch_commit_rewrite",
                arguments="{}",
            )
            tool_result = json.dumps(
                result.commit_result,
                ensure_ascii=False,
                separators=(",", ":"),
            )
            owned_messages = (
                UserMessage(content=query),
                AssistantMessage(content="", tool_calls=[tool_call]),
                ToolMessage(content=tool_result, tool_call_id=tool_call_id),
                AssistantMessage(content=result.message),
            )
            messages_added = True
            await context.add_messages(list(owned_messages))
            current_messages = list(context.get_messages())
            before_count = len(context_messages_before)
            if (
                current_messages[:before_count] != context_messages_before
                or tuple(current_messages[before_count:]) != owned_messages
            ):
                raise RuntimeError("context message write was incomplete")
            state_updated = True
            session.update_state(next_state)
            if any(
                session.get_state(key) != expected
                for key, expected in next_state.items()
            ):
                raise RuntimeError("session state write was incomplete")
            context_states = await context_engine.save_contexts(session)
            if (
                not isinstance(context_states, dict)
                or session.get_state("context") != context_states
            ):
                raise RuntimeError("context local state write was incomplete")
            await session.commit()
            return True
        except asyncio.CancelledError:
            await rollback()
            raise
        except Exception as exc:  # noqa: BLE001
            logger.error(
                "[DeepResearchRewriteFastPath] persist tool result failed "
                "session_id=%s error_type=%s",
                session_id,
                type(exc).__name__,
            )
            await rollback()
            return False

    def _is_stream_rewrite_fast_path_eligible(
        self,
        request: AgentRequest,
        *,
        pending_goal_op: dict[str, Any] | None,
        attach_goal_request: bool,
        goal_stream_request: bool,
    ) -> bool:
        """Limit rewrite bypasses to an idle, ordinary single-agent turn."""
        if pending_goal_op is not None or attach_goal_request or goal_stream_request:
            return False
        params = request.params if isinstance(request.params, dict) else {}
        if "answers" in params:
            return False
        if self._should_inject_into_existing_interaction(params):
            return False
        instance = getattr(self, "_instance", None)
        if instance is None or getattr(instance, "active_round", None) is not None:
            return False
        return not self._goal_record_is_active()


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
        # Symmetric with process_message_stream_impl: hosted approval answers
        # must resolve the pending Future, not start a new agent round.
        _params = request.params if isinstance(request.params, dict) else {}
        _approval_id = str(_params.get("request_id") or "").strip()
        if _is_subagent_approval_answer(_approval_id, _params):
            resolved = _resolve_subagent_approval_answer(
                request, _approval_id, _params.get("answers", [])
            )
            logger.info(
                "[JiuWenSwarmDeepAdapter] subagent approval resolved via chat.send "
                "(non-stream): request_id=%s approval_id=%s resolved=%s",
                request.request_id,
                _approval_id,
                resolved,
            )
            if resolved:
                # Same as the streaming path: an accepted answer resumes the
                # interrupted run, so mark paused -> resumed before the next card
                # is emitted. On the root adapter the phase lives on the session
                # adapter, so mark there.
                phase_adapter = (
                    self
                    if self._is_session_scoped_adapter
                    else self._get_cached_session_adapter(request.session_id)
                )
                if phase_adapter is not None:
                    phase_adapter.mark_interrupt_resumed_inmemory(
                        source=resolve_subagent_approval_source(_approval_id, _params)
                    )
            return AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=True,
                payload={
                    "accepted": True,
                    "resolved": resolved,
                    "event_type": "runtime.accepted",
                },
                metadata=request.metadata,
            )

        try:
            requested_report_type = _extract_requested_report_type(request)
        except ValueError as exc:
            return AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=False,
                payload={"error_code": "invalid_request", "error": str(exc)},
                metadata=request.metadata,
            )
        deepresearch_followup = _extract_deepresearch_followup(request)

        if not self._is_session_scoped_adapter:
            from jiuwenswarm.server.runtime.agent_adapter.team_helpers import get_team_stopping_error

            stopping_error = await get_team_stopping_error(request, inputs.get("query"))
            if stopping_error is not None:
                return AgentResponse(
                    request_id=request.request_id, channel_id=request.channel_id,
                    ok=False, payload=stopping_error, metadata=request.metadata,
                )
            # 提前绑定 LLM trace ContextVar，使 supervisor task（由
            # _get_or_create_session_adapter → start_interaction →
            # self._instance.start() 经 asyncio.create_task 创建）继承正确的
            # session_id / request_id。否则 task 上下文里恒为空，
            # LLM_IO_TRACE 行全部 session_id='' request_id=''。
            _early_trace_sid = _LLM_TRACE_SESSION_ID.set(
                request.session_id or "default"
            )
            _early_log_sid = set_log_session_id(request.session_id)
            _early_trace_rid = _LLM_TRACE_REQUEST_ID.set(
                request.request_id or ""
            )
            _early_trace_iter = _LLM_TRACE_ITERATION.set(0)
            _early_trace_model = _LLM_TRACE_MODEL_NAME.set(
                getattr(self, "_model", None)
                and getattr(self._model, "model_config", None)
                and getattr(self._model.model_config, "model_name", "")
                or ""
            )
            session_adapter = await self._get_or_create_session_adapter(
                request.session_id,
                request=request,
                history_before_request_id=request.request_id,
            )
            # 同流式路径：team 模式控制续接跳过 request-scoped MCP 注册，
            # 避免与持有生命周期锁的被中断原始请求死锁。
            from jiuwenswarm.server.runtime.agent_adapter.team_helpers import (
                is_team_control_continuation,
            )

            request_mcp = None
            try:
                # Session preparation can yield while cancellation begins.
                stopping_error = await get_team_stopping_error(request, inputs.get("query"))
                if stopping_error is not None:
                    return AgentResponse(
                        request_id=request.request_id, channel_id=request.channel_id,
                        ok=False, payload=stopping_error, metadata=request.metadata,
                    )
                if not is_team_control_continuation(request, inputs.get("query")):
                    try:
                        request_mcp = await session_adapter.register_request_scoped_office_claw_mcp(request)
                    except McpRegistryChatError as mcp_err:
                        return AgentResponse(
                            request_id=request.request_id,
                            channel_id=request.channel_id,
                            ok=False,
                            payload={"error": str(mcp_err)},
                            metadata=request.metadata,
                        )
                with bind_active_office_claw_mcp_tools(
                    request_mcp.tool_ids if request_mcp is not None else ()
                ):
                    return await session_adapter.process_message_impl(request, inputs)
            finally:
                _LLM_TRACE_SESSION_ID.reset(_early_trace_sid)
                reset_log_session_id(_early_log_sid)
                _LLM_TRACE_REQUEST_ID.reset(_early_trace_rid)
                _LLM_TRACE_ITERATION.reset(_early_trace_iter)
                _LLM_TRACE_MODEL_NAME.reset(_early_trace_model)
                try:
                    await session_adapter.cleanup_request_scoped_office_claw_mcp(request_mcp)
                finally:
                    await self._evict_idle_session_adapters()

        if self._deepresearch_rewrite_tx_uncertain:
            return AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=False,
                payload={
                    "error_code": _DEEPRESEARCH_CHECKPOINT_UNCERTAIN,
                    "error": _DEEPRESEARCH_CHECKPOINT_UNCERTAIN_MESSAGE,
                },
                metadata=request.metadata,
            )

        if self._instance is None:
            raise RuntimeError("JiuWenSwarmDeepAdapter 未初始化，请先调用 create_instance()")

        # 企业 MCP：每轮开始前把 config 新增/变更的 enabled server 同步进运行时
        # （TTL 刷新只遍历已注册集合，发现不了新 server）。对账基准与
        # create_instance/reload 同源：企业配置源叠加企业 MCP 策略，yaml 配置源
        # 与注册侧一致不叠加（叠加会摘掉本地 server）。失败不阻塞对话，契约见 B_06。
        try:
            from jiuwenswarm.common.config_provider import (
                ConfigSource,
                apply_enterprise_mcp,
                resolve_config_source,
            )

            base = get_config()
            if resolve_config_source() is ConfigSource.ENTERPRISE:
                base = apply_enterprise_mcp(base, self._enterprise_config)[0]
            await self._sync_mcp_servers_for_runtime(base, tag="agent.chat")
        except Exception as exc:  # noqa: BLE001 — never block the user turn
            logger.warning(
                "[JiuWenSwarmDeepAdapter] agent.chat MCP sync failed: %s", exc
            )

        # 企业 MCP：按 TTL 重新 list_tools，使会话中途新增的远端工具对本轮可见。
        await self._refresh_stale_mcp_tool_lists()

        self._inject_extension_config_into_inputs(inputs)
        _inject_model_selection_into_inputs(request, inputs)
        _inject_model_routing_into_inputs(request, inputs)
        _inject_request_id_into_inputs(request, inputs)

        _req_model = (request.params.get("model_name") or "") if isinstance(request.params, dict) else ""
        if not self._has_valid_model_config(_req_model):
            return AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=False,
                payload={"error": "模型未正确配置，请先配置模型信息"},
                metadata=request.metadata,
            )

        try:
            await self._sync_rsi_session_harness(request)
        except Exception as exc:
            logger.exception("RSI Harness 会话同步失败，返回聊天错误响应")
            return AgentResponse(
                request_id=request.request_id, channel_id=request.channel_id, ok=False,
                payload={"error_code": "rsi_harness_selection_failed", "error": str(exc)},
                metadata=request.metadata,
            )

        session_id = request.session_id or "default"
        query = request.params.get("query", "")
        mode = request.params.get("mode", "agent")

        # [CRON-CTX] 非流式入口：与流式对称，只恢复 cron_*。
        # 对不上暂停工具的审批点击在这里停下，不再当成新的用户消息。
        if await self._block_stale_cron_permission_resume(request):
            return AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=False,
                payload={
                    "event_type": "chat.error",
                    "error": self._STALE_CRON_PERMISSION_TEXT,
                },
                metadata=request.metadata,
            )
        elif str(session_id).startswith("cron_"):
            # 普通续聊：与审批续跑共享空上下文恢复（docstring 已声明覆盖续聊）。
            await self._recover_cron_session_context(
                session_id, str(request.request_id or ""),
            )

        token_trace_sid = _LLM_TRACE_SESSION_ID.set(session_id)
        token_log_sid = set_log_session_id(request.session_id)
        token_trace_rid = _LLM_TRACE_REQUEST_ID.set(request.request_id or "")
        token_trace_iter = _LLM_TRACE_ITERATION.set(0)
        token_trace_model = _LLM_TRACE_MODEL_NAME.set(
            getattr(self, "_model", None) and getattr(self._model, "model_config", None)
            and getattr(self._model.model_config, "model_name", "") or ""
        )
        from jiuwenswarm.gateway.cron.enterprise_gate import extract_routing_triple

        from jiuwenswarm.agents.harness.common.tools.deepresearch.materials import context_from_request
        material_context = context_from_request(
            request.params,
            scope="|".join(
                str(v or "") for v in (request.service_id, request.workspace_key, request.agent_id, session_id)
            ),
            output_dir=self._deepresearch_artifact_output_dir(request.params.get("project_dir")),
        )
        self._current_request_route = {
            "materials_context": material_context,
            "deepresearch_followup": deepresearch_followup,
            "session_id": session_id,
            "request_id": request.request_id or "",
            "channel_id": request.channel_id or "",
            "resource_id": extract_routing_triple(request.metadata, request.params)[1] or "",
            "output_dir": self._deepresearch_artifact_output_dir(
                request.params.get("project_dir")
                if isinstance(request.params, dict)
                else None
            ),
        }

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
            followup_prompt = _extract_followup_prompt(slash_result)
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
            workspace_dir=inputs.get("workspace_dir"),
            project_dir=(request.params.get("project_dir") if isinstance(request.params, dict) else None),
            params=request.params if isinstance(request.params, dict) else None,
            request=request,
        )
        token_cid = None
        token_perm = None
        token_perm_sid = None
        token_perm_agent = None
        request_env_tokens = None
        session_active = False
        session_task_registered = False
        perf_context_initialized = False
        image_files_token = None
        _run_span: Any = None
        collected_content: list[str] = []
        error_text: str | None = None
        interaction_stream = None
        interaction_stream_abort = True
        error_terminal_stop = False
        first_byte_marked = False
        perf_summary_status = "ok"
        try:
            self._runtime_cron_tool_context.remember_current_binding()
            token_cid = TOOL_PERMISSION_CHANNEL_ID.set((request.channel_id or "").strip())
            token_perm = setup_permission_context(request)
            token_perm_sid = setup_permissions_session_scope(
                session_id,
                sessions_root=_permissions_sessions_dir_for_request(request),
            )
            self._remember_permission_routing(request=request)
            if not is_enterprise():
                self._refresh_standard_agent_permissions_body(request)
            token_perm_agent = self._bind_agent_permissions_base()
            resolved_model = self._resolve_model_for_request(request)
            self._apply_model_to_react_agent(resolved_model)
            await self._maybe_apply_pending_reload()
            self._apply_request_context_window(
                request,
                session_id,
                model_name=str(
                    getattr(getattr(resolved_model, "model_config", None), "model_name", "")
                    or ""
                ),
            )
            self._update_permission_rail(self._config_base_cache)
            request_env_tokens = self._bind_request_env_overlay()
            self._mark_session_active(session_id)
            session_active = True
            self._register_session_agent_task(session_id)
            session_task_registered = True
            if self._stream_event_rail is not None:
                self._stream_event_rail.reset_abort(session_id)
            set_perf_summary_context(
                getattr(self, "_request_summary_rail", None),
                channel_id=request.channel_id or "",
                session_id=request.session_id or "",
                request_id=request.request_id or "",
                mode=mode,
                requested_report_type=requested_report_type,
                deepresearch_followup=deepresearch_followup,
            )
            perf_context_initialized = True
        except BaseException:
            cleanup_steps: list[Callable[[], None]] = []
            if perf_context_initialized:
                cleanup_steps.append(
                    lambda: clear_perf_summary_context(
                        getattr(self, "_request_summary_rail", None),
                        session_id=session_id,
                        request_id=request.request_id,
                    )
                )
            if session_task_registered:
                cleanup_steps.append(lambda: self._unregister_session_agent_task(session_id))
            if session_active:
                cleanup_steps.append(lambda: self._unmark_session_active(session_id))
            if request_env_tokens is not None:
                cleanup_steps.append(
                    lambda: self._reset_request_env_bindings(*request_env_tokens)
                )
            if token_perm_agent is not None:
                cleanup_steps.append(lambda: reset_permissions_agent_base(token_perm_agent))
            if token_perm_sid is not None:
                cleanup_steps.append(
                    lambda: reset_permissions_session_scope(token_perm_sid)
                )
            if token_perm is not None:
                cleanup_steps.append(lambda: cleanup_permission_context(token_perm))
            if token_cid is not None:
                cleanup_steps.append(lambda: TOOL_PERMISSION_CHANNEL_ID.reset(token_cid))
            cleanup_steps.extend(
                (
                    lambda: _reset_runtime_cron_context(
                        cron_context_tokens,
                        suppress_errors=True,
                    ),
                    lambda: _LLM_TRACE_MODEL_NAME.reset(token_trace_model),
                    lambda: _LLM_TRACE_ITERATION.reset(token_trace_iter),
                    lambda: _LLM_TRACE_REQUEST_ID.reset(token_trace_rid),
                    lambda: _LLM_TRACE_SESSION_ID.reset(token_trace_sid),
                    lambda: reset_log_session_id(token_log_sid),
                )
            )
            for cleanup_step in cleanup_steps:
                try:
                    cleanup_step()
                except BaseException:
                    continue
            raise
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
                    eternal_conversation_enabled=_resolve_eternal_conversation_enabled(
                        request.params
                    ),
                    interaction_resume=_is_eternal_interaction_resume(request.params),
                    interactive_ask=_extract_request_interactive_ask(request),
                    request_system_prompt=_extract_request_system_prompt(request),
                    files=(
                        request.params.get("files")
                        if isinstance(request.params, dict) else None
                    ),
                )
            )
            html_followup_result = None
            if self._is_stream_rewrite_fast_path_eligible(
                request,
                pending_goal_op=_structured_goal_op_from_request(request),
                attach_goal_request=_wants_attach_goal(request.params),
                goal_stream_request=False,
            ):
                html_followup_result = (
                    await self._run_deepresearch_rewrite_html_transaction(
                        query,
                        session_id=session_id,
                    )
                )
            if html_followup_result is not None:
                if html_followup_result.status != "completed":
                    perf_summary_status = "error"
                return AgentResponse(
                    request_id=request.request_id,
                    channel_id=request.channel_id,
                    ok=html_followup_result.status == "completed",
                    payload={"content": html_followup_result.message},
                    metadata=request.metadata,
                )
            inputs = dict(inputs)
            inputs = _prepare_multimodal_image_inputs(
                request,
                inputs,
            )
            enable_read_image_multimodal = self._native_image_input_enabled(
                self._config_cache,
                resolved_model,
            )
            from jiuwenswarm.agents.harness.common.multimodal import (
                set_current_multimodal_image_files,
                store_current_multimodal_image_files_on_agent,
            )

            image_files = inputs.pop("_multimodal_image_files", []) or []
            image_files_token = set_current_multimodal_image_files(image_files)
            # ContextVar 不跨「请求协程 → agent 任务」边界，镜像到 DeepAgent 实例跨边界读。
            store_current_multimodal_image_files_on_agent(self._instance, image_files)
            # Sync single-agent / coding-agent observability with current
            # config before running, and open a root span so OtelCallbackHandler
            # has a parent for LLM/tool spans (see streaming path for details).
            from openjiuwen.harness.observability import (
                close_agent_run_span,
                open_agent_run_span,
            )
            from jiuwenswarm.agents.harness.agent_observability import (
                sync_agent_observability,
            )
            sync_agent_observability()
            _run_span = open_agent_run_span(
                session_id=session_id,
                request_id=request.request_id,
                mode=_resolve_observability_mode(request.params),
            )
            attach_goal = _wants_attach_goal(request.params)
            dispatch_mode = _resolve_input_dispatch_mode(request.params)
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
                # Idle → become the reader; busy → inject into the existing stream.
                interaction_stream = await self._instance.attach_output()
                await self._instance.send_input(
                    SendInputRequest(
                        request_id=request.request_id,
                        inputs=inputs,
                        mode=dispatch_mode,
                    )
                )
            else:
                steal_output = self._should_steal_output_lease(
                    request.params, req_method=request.req_method
                )
                interaction_stream = await call_attach_output(
                    self._instance, steal=steal_output
                )
                if interaction_stream is not None:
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
            async for chunk in interaction_stream:
                if hasattr(chunk, "type") and hasattr(chunk, "payload"):
                    if chunk.type in ("llm_output", "answer"):
                        text = (
                            chunk.payload.get("content", "")
                            if isinstance(chunk.payload, dict)
                            else str(chunk.payload)
                        )
                        if text:
                            collected_content.append(text)
                            if not first_byte_marked:
                                first_byte_marked = True
                                mark_request_first_byte()
                        # CR-12413-001（#8387 同族）：answer 形态错误帧
                        # （answer + result_type="error"，事故根因形态）不带
                        # content 键——只收 content 的旧实现取到空串，静默吞错
                        # 且流不停，锁泄漏在非流式子场景原样残留。answer 是该
                        # 分支里唯一能解析出错误终态的类型（llm_output 恒为
                        # delta），补解析判定与下方 else 分支同口径。
                        if chunk.type == "answer":
                            parsed = _parse_stream_chunk(
                                chunk,
                                _parent_session_id=session_id,
                            )
                            if parsed is not None:
                                event_type = str(
                                    parsed.get("event_type") or ""
                                ).strip()
                                if event_type in (
                                    "chat.error",
                                    "error",
                                    ERROR_EVENT_TYPE,
                                ):
                                    err = (
                                        parsed.get("error")
                                        or parsed.get("message")
                                        or ""
                                    )
                                    if err:
                                        error_text = str(err)
                                        perf_summary_status = "error"
                                    if _is_request_terminal_error_frame(
                                        parsed,
                                        raw_payload=getattr(
                                            chunk, "payload", chunk
                                        ),
                                    ):
                                        # ⑨ 非流式同口径：错误终态
                                        # 帧后停止消费，finally close(abort)
                                        # 终止错误帧后仍续跑的 run。
                                        error_terminal_stop = True
                                        logger.info(
                                            "[JiuWenSwarmDeepAdapter] error terminal "
                                            "stops non-stream consumer: "
                                            "request_id=%s session_id=%s",
                                            request.request_id,
                                            session_id,
                                        )
                                        break
                    else:
                        # check for error in other typed chunks (e.g. controller_output.task_failed)
                        parsed = _parse_stream_chunk(
                            chunk,
                            _parent_session_id=session_id,
                        )
                        if parsed is not None:
                            event_type = str(parsed.get("event_type") or "").strip()
                            if event_type in ("chat.error", "error", ERROR_EVENT_TYPE):
                                err = parsed.get("error") or parsed.get("message") or ""
                                if err:
                                    error_text = str(err)
                                    perf_summary_status = "error"
                                if _is_request_terminal_error_frame(
                                    parsed,
                                    raw_payload=getattr(chunk, "payload", chunk),
                                ):
                                    # ⑨ 非流式同口径：错误终态
                                    # 帧后停止消费，finally close(abort) 终止错误帧后
                                    # 仍续跑的 run。本路径无 HITL 卡，无暂停豁免；
                                    # 口径对齐 B_13（execution.error 同为终态）。
                                    error_terminal_stop = True
                                    logger.info(
                                        "[JiuWenSwarmDeepAdapter] error terminal stops "
                                        "non-stream consumer: request_id=%s session_id=%s",
                                        request.request_id,
                                        session_id,
                                    )
                                    break
                else:
                    parsed = _parse_stream_chunk(chunk)
                    if parsed is not None:
                        text = parsed.get("content", "")
                        if text:
                            collected_content.append(text)
                            if not first_byte_marked:
                                first_byte_marked = True
                                mark_request_first_byte()
            # ⑨ 错误终态停流保持 abort=True：finally 的
            # close(abort_active_round) 负责终止错误帧后仍续跑的 run；
            # 正常完成才复位。
            if not error_terminal_stop:
                interaction_stream_abort = False
        except asyncio.CancelledError:
            perf_summary_status = "cancelled"
            logger.info(
                "[JiuWenSwarmDeepAdapter] Agent 任务被取消: request_id=%s session_id=%s",
                request.request_id,
                session_id,
            )
            self._revoke_main_skill_authorization(
                session_id,
                reason="task_cancelled",
            )
            raise
        except Exception as e:
            perf_summary_status = "error"
            logger.error("[JiuWenSwarmDeepAdapter] Agent 任务执行异常: %s", e)
            self._revoke_main_skill_authorization(
                session_id,
                reason="task_error",
            )
            raise
        finally:
            active_error = sys.exc_info()[1]
            cleanup_error: BaseException | None = None
            if interaction_stream is not None:
                try:
                    await interaction_stream.close(
                        abort_active_round=interaction_stream_abort,
                    )
                except BaseException as exc:
                    cleanup_error = exc
                    logger.warning(
                        "[JiuWenSwarmDeepAdapter] cleanup failed: "
                        "step=interaction_stream error_type=%s",
                        type(exc).__name__,
                    )
            cleanup_steps: list[tuple[str, Callable[[], None]]] = []
            if _run_span is not None:
                cleanup_steps.append(
                    ("run_span", lambda: close_agent_run_span(_run_span, session_id=session_id))
                )
            if image_files_token is not None:
                from jiuwenswarm.agents.harness.common.multimodal import (
                    reset_current_multimodal_image_files,
                )
                cleanup_steps.append(
                    (
                        "multimodal_images",
                        lambda: reset_current_multimodal_image_files(image_files_token),
                    )
                )
            if perf_context_initialized:
                cleanup_steps.extend(
                    (
                        (
                            "perf_finalize",
                            lambda: finalize_perf_summary_request(
                                request.request_id,
                                status=perf_summary_status,
                            ),
                        ),
                        (
                            "perf_context",
                            lambda: clear_perf_summary_context(
                                getattr(self, "_request_summary_rail", None),
                                session_id=session_id,
                                request_id=request.request_id,
                            ),
                        ),
                    )
                )
            if session_task_registered:
                cleanup_steps.append(
                    ("session_task", lambda: self._unregister_session_agent_task(session_id))
                )
            if session_active:
                cleanup_steps.append(
                    ("session_active", lambda: self._unmark_session_active(session_id))
                )
            if request_env_tokens is not None:
                cleanup_steps.append(
                    (
                        "request_env",
                        lambda: self._reset_request_env_bindings(*request_env_tokens),
                    )
                )
            if token_perm_sid is not None:
                cleanup_steps.append(
                    (
                        "permission_session",
                        lambda: reset_permissions_session_scope(token_perm_sid),
                    )
                )
            if token_perm_agent is not None:
                cleanup_steps.append(
                    (
                        "permission_agent",
                        lambda: reset_permissions_agent_base(token_perm_agent),
                    )
                )
            if token_perm is not None:
                cleanup_steps.append(
                    ("permission", lambda: cleanup_permission_context(token_perm))
                )
            if token_cid is not None:
                cleanup_steps.append(
                    ("permission_channel", lambda: TOOL_PERMISSION_CHANNEL_ID.reset(token_cid))
                )
            cleanup_steps.extend(
                (
                    ("runtime_context", lambda: _reset_runtime_cron_context(cron_context_tokens)),
                    ("trace_model", lambda: _LLM_TRACE_MODEL_NAME.reset(token_trace_model)),
                    ("trace_iteration", lambda: _LLM_TRACE_ITERATION.reset(token_trace_iter)),
                    ("trace_request", lambda: _LLM_TRACE_REQUEST_ID.reset(token_trace_rid)),
                    ("trace_session", lambda: _LLM_TRACE_SESSION_ID.reset(token_trace_sid)),
                    ("log_session", lambda: reset_log_session_id(token_log_sid)),
                )
            )
            step_error = _run_cleanup_steps(cleanup_steps)
            if cleanup_error is None:
                cleanup_error = step_error
            try:
                await self._maybe_apply_pending_reload()
            except BaseException as exc:
                if cleanup_error is None:
                    cleanup_error = exc
                logger.warning(
                    "[JiuWenSwarmDeepAdapter] cleanup failed: "
                    "step=pending_reload error_type=%s",
                    type(exc).__name__,
                )
            # [CRON-CTX] 非流式 cron 执行收尾补 commit：对齐流式路径的自动落盘。
            # 根因：cron 走非流式 _inner_invoke，其 commit 挂在 need_cleanup 下，
            # 而 adapter 提前绑定了 session 致 need_cleanup=False，commit 被跳过，
            # cron_* 在 checkpointer 恒为空、web 恢复读不到历史。此处显式补一次。
            if str(session_id).startswith("cron_"):
                try:
                    await self._persist_cron_checkpoint(session_id, request.request_id)
                except BaseException as exc:
                    if cleanup_error is None:
                        cleanup_error = exc
                    logger.warning(
                        "[JiuWenSwarmDeepAdapter] cleanup failed: "
                        "step=cron_checkpoint error_type=%s",
                        type(exc).__name__,
                    )
                try:
                    self._clear_hitl_awaiting_if_interrupt_gone(session_id)
                except BaseException as exc:
                    if cleanup_error is None:
                        cleanup_error = exc
                    logger.warning(
                        "[JiuWenSwarmDeepAdapter] cleanup failed: "
                        "step=hitl_awaiting_clear error_type=%s",
                        type(exc).__name__,
                    )
            if active_error is None and cleanup_error is not None:
                raise cleanup_error

        content = "".join(collected_content) if collected_content else ""

        if not content and error_text:
            return AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=False,
                payload={"error": error_text},
                metadata=request.metadata,
            )

        return AgentResponse(
            request_id=request.request_id,
            channel_id=request.channel_id,
            ok=True,
            payload={"content": content},
            metadata=request.metadata,
        )

    async def _resolve_steering_runtime(self, mode: str, channel_id: str) -> Any:
        from jiuwenswarm.server.runtime.agent_adapter.steering import TEAM_MODES

        if mode in TEAM_MODES:
            from jiuwenswarm.agents.harness.team.team_manager import peek_team_manager

            manager = peek_team_manager()
            if manager is None:
                return None
            return await manager.get_active_steering_leader(self._parent_session_id)
        return self._instance

    def owns_steering_request(self, request: AgentRequest) -> bool:
        adapter = self if self._is_session_scoped_adapter else self._get_cached_session_adapter(request.session_id)
        control = getattr(adapter, "_steering_control", None)
        return control is not None and control.owns(request)

    async def process_steering(self, request: AgentRequest, *, query: bool) -> dict[str, Any]:
        adapter = self if self._is_session_scoped_adapter else self._get_cached_session_adapter(request.session_id)
        control = getattr(adapter, "_steering_control", None)
        if control is None:
            return {"status": "unknown"} if query else {"status": "not_applied", "reason": "RUN_NOT_ACTIVE"}
        return await control.handle(request, query=query)

    def _should_bind_steering_request(
        self, request: AgentRequest, inputs: dict[str, Any]
    ) -> bool:
        from jiuwenswarm.server.runtime.agent_adapter.team_helpers import is_team_control_continuation

        if (
            not self._is_session_scoped_adapter
            or request.req_method not in (ReqMethod.CHAT_SEND, ReqMethod.CHAT_RESUME)
            or self._should_inject_into_existing_interaction(request.params)
        ):
            return False
        if _is_subagent_approval_answer(
            str((request.params or {}).get("request_id") or ""), request.params
        ):
            return False
        return not is_team_control_continuation(request, inputs.get("query"))

    async def process_message_stream_impl(
        self, request: AgentRequest, inputs: dict[str, Any]
    ) -> AsyncIterator[AgentResponseChunk]:
        from jiuwenswarm.server.runtime.agent_adapter.steering import SteeringSession

        binding = None
        if self._should_bind_steering_request(request, inputs):
            if getattr(self, "_steering_control", None) is None:
                self._steering_control = SteeringSession(self._resolve_steering_runtime)
            binding = self._steering_control.bind_request(request)
        terminal_chunks: list[AgentResponseChunk] = []
        try:
            async with aclosing(self._process_message_stream_impl(request, inputs)) as stream:
                async for chunk in stream:
                    # A session child must finish its steering scope before a
                    # pause/final. The parent separately waits for request MCP
                    # cleanup, then forwards the boundary before idle eviction.
                    if (
                        self._is_session_scoped_adapter
                        and chunk.is_complete
                        and chunk.request_id == request.request_id
                    ):
                        terminal_chunks.append(chunk)
                    else:
                        yield chunk
        finally:
            if binding is not None:
                await self._steering_control.finish_request(binding)
        # Cleanup errors and cancellation propagate without a success boundary.
        for chunk in terminal_chunks:
            yield chunk

    async def _process_message_stream_impl(
        self, request: AgentRequest, inputs: dict[str, Any]
    ) -> AsyncIterator[AgentResponseChunk]:
        """Execute a streaming request; yield response chunks.

        Args:
            request: AgentRequest 对象
            inputs: 已构建好的输入字典，包含 conversation_id 和 query

        Yields:
            AgentResponseChunk 流式响应块
        """
        try:
            requested_report_type = _extract_requested_report_type(request)
        except ValueError as exc:
            yield AgentResponseChunk(
                request_id=request.request_id,
                channel_id=request.channel_id,
                payload={
                    "event_type": "chat.error",
                    "error_code": "invalid_request",
                    "error": str(exc),
                },
                is_complete=True,
                metadata=request.metadata or {},
            )
            return
        deepresearch_followup = _extract_deepresearch_followup(request)

        # Start of this adapter's own share of the turn; reported on the
        # "entering runner streaming" line so the pre-dispatch work is visible.
        stream_impl_started_at = time.monotonic()
        # OfficeClaw / relay resume hosted subagent cards as streaming chat.send
        # (answers + source), not chat.user_answer. Resolve the pending Future
        # here and ACK — never steal the parent output lease / start a new round.
        _params = request.params if isinstance(request.params, dict) else {}
        _approval_id = str(_params.get("request_id") or "").strip()
        if _is_subagent_approval_answer(_approval_id, _params):
            resolved = _resolve_subagent_approval_answer(
                request, _approval_id, _params.get("answers", [])
            )
            logger.info(
                "[JiuWenSwarmDeepAdapter] subagent approval resolved via chat.send: "
                "request_id=%s approval_id=%s resolved=%s",
                request.request_id,
                _approval_id,
                resolved,
            )
            if resolved:
                # The hosted approval resume is ACK-only and never emits a
                # RESUME_SIGNAL chunk, so mark the phase here: an accepted answer
                # resumes the interrupted run (paused -> resumed). Idempotent:
                # the helper only transitions from paused. On the root adapter the
                # phase lives on the session adapter, so mark there.
                phase_adapter = (
                    self
                    if self._is_session_scoped_adapter
                    else self._get_cached_session_adapter(request.session_id)
                )
                if phase_adapter is not None:
                    phase_adapter.mark_interrupt_resumed_inmemory(
                        source=resolve_subagent_approval_source(_approval_id, _params)
                    )
            yield AgentResponseChunk(
                request_id=request.request_id,
                channel_id=request.channel_id,
                payload={
                    "event_type": "runtime.accepted",
                    "request_id": request.request_id,
                    "resolved": resolved,
                },
                is_complete=False,
            )
            yield AgentResponseChunk(
                request_id=request.request_id,
                channel_id=request.channel_id,
                payload=None,
                is_complete=True,
            )
            return
        if not self._is_session_scoped_adapter:
            from jiuwenswarm.server.runtime.agent_adapter.team_helpers import get_team_stopping_error

            stopping_error = await get_team_stopping_error(request, inputs.get("query"))
            if stopping_error is not None:
                yield AgentResponseChunk(
                    request_id=request.request_id, channel_id=request.channel_id,
                    payload=stopping_error, is_complete=True, metadata=request.metadata or {},
                )
                return
            # 提前绑定 LLM trace ContextVar，使 supervisor task（由
            # _get_or_create_session_adapter → start_interaction →
            # self._instance.start() 经 asyncio.create_task 创建）继承正确的
            # session_id / request_id。否则 task 上下文里恒为空，
            # LLM_IO_TRACE 行全部 session_id='' request_id=''。
            _early_trace_sid = _LLM_TRACE_SESSION_ID.set(
                request.session_id or "default"
            )
            _early_log_sid = set_log_session_id(request.session_id)
            _early_trace_rid = _LLM_TRACE_REQUEST_ID.set(
                request.request_id or ""
            )
            _early_trace_iter = _LLM_TRACE_ITERATION.set(0)
            _early_trace_model = _LLM_TRACE_MODEL_NAME.set(
                getattr(self, "_model", None)
                and getattr(self._model, "model_config", None)
                and getattr(self._model.model_config, "model_name", "")
                or ""
            )
            session_adapter = await self._get_or_create_session_adapter(
                request.session_id,
                request=request,
                history_before_request_id=request.request_id,
            )
            # team 模式控制续接（ask_user/permission 作答）只负责把答案经
            # interact() 投递给存活的 runtime，自身不执行工具；被中断的原始
            # 请求仍持有 request-scoped MCP 生命周期锁，此处再注册会与其
            # 互相等待形成死锁，故跳过注册、沿用原始请求的注册。
            from jiuwenswarm.server.runtime.agent_adapter.team_helpers import (
                is_team_control_continuation,
            )

            request_mcp = None
            terminal_chunks: list[AgentResponseChunk] = []
            try:
                try:
                    # Session preparation can yield while cancellation begins.
                    stopping_error = await get_team_stopping_error(request, inputs.get("query"))
                    if stopping_error is not None:
                        terminal_chunks.append(AgentResponseChunk(
                            request_id=request.request_id, channel_id=request.channel_id,
                            payload=stopping_error, is_complete=True, metadata=request.metadata or {},
                        ))
                    else:
                        try:
                            if not is_team_control_continuation(request, inputs.get("query")):
                                request_mcp = await session_adapter.register_request_scoped_office_claw_mcp(request)
                        except McpRegistryChatError as mcp_err:
                            terminal_chunks.append(AgentResponseChunk(
                                request_id=request.request_id,
                                channel_id=request.channel_id,
                                payload={"event_type": "chat.error", "error": str(mcp_err)},
                                is_complete=True,
                                metadata=request.metadata or {},
                            ))
                        else:
                            with bind_active_office_claw_mcp_tools(
                                request_mcp.tool_ids if request_mcp is not None else ()
                            ):
                                async with aclosing(
                                    session_adapter.process_message_stream_impl(request, inputs)
                                ) as stream:
                                    async for chunk in stream:
                                        if chunk.is_complete and chunk.request_id == request.request_id:
                                            terminal_chunks.append(chunk)
                                        else:
                                            yield chunk
                finally:
                    _LLM_TRACE_SESSION_ID.reset(_early_trace_sid)
                    reset_log_session_id(_early_log_sid)
                    _LLM_TRACE_REQUEST_ID.reset(_early_trace_rid)
                    _LLM_TRACE_ITERATION.reset(_early_trace_iter)
                    _LLM_TRACE_MODEL_NAME.reset(_early_trace_model)
                    await session_adapter.cleanup_request_scoped_office_claw_mcp(request_mcp)
                # The child has finished its steering scope and this request's
                # MCP resources are released. Unrelated idle-session maintenance
                # must not delay or invalidate the current request's boundary.
                for chunk in terminal_chunks:
                    yield chunk
            finally:
                try:
                    await self._evict_idle_session_adapters()
                except Exception:
                    logger.warning(
                        "[JiuWenSwarmDeepAdapter] idle session eviction failed after request: request_id=%s",
                        request.request_id,
                        exc_info=True,
                    )
            return

        if self._deepresearch_rewrite_tx_uncertain:
            yield AgentResponseChunk(
                request_id=request.request_id,
                channel_id=request.channel_id,
                payload={
                    "event_type": "chat.error",
                    "error_code": _DEEPRESEARCH_CHECKPOINT_UNCERTAIN,
                    "error": _DEEPRESEARCH_CHECKPOINT_UNCERTAIN_MESSAGE,
                },
                is_complete=True,
                metadata=request.metadata or {},
            )
            return

        if self._instance is None:
            raise RuntimeError("JiuWenSwarmDeepAdapter 未初始化，请先调用 create_instance()")

        # 企业 MCP：与 process_message_impl 对齐，每轮 chat 前同步 config 里
        # 新增/变更的 enabled server（对账基准按配置源分流，见该处注释）；
        # 失败不阻塞对话，契约见 B_06。
        try:
            from jiuwenswarm.common.config_provider import (
                ConfigSource,
                apply_enterprise_mcp,
                resolve_config_source,
            )

            base = get_config()
            if resolve_config_source() is ConfigSource.ENTERPRISE:
                base = apply_enterprise_mcp(base, self._enterprise_config)[0]
            await self._sync_mcp_servers_for_runtime(base, tag="agent.chat")
        except Exception as exc:  # noqa: BLE001 — never block the user turn
            logger.warning(
                "[JiuWenSwarmDeepAdapter] agent.chat MCP sync failed: %s", exc
            )

        # 企业 MCP：按 TTL 重新 list_tools，使会话中途新增的远端工具对本轮可见。
        await self._refresh_stale_mcp_tool_lists()

        self._inject_extension_config_into_inputs(inputs)
        _inject_model_selection_into_inputs(request, inputs)
        _inject_model_routing_into_inputs(request, inputs)
        _inject_request_id_into_inputs(request, inputs)

        is_skill_turbo_resume_request = bool(_params.get("answers")) and (
            str(_params.get("source") or "").strip() == "ask_user_interrupt"
        )
        if is_skill_turbo_resume_request:
            await self._maybe_apply_pending_reload()

        _req_model = (request.params.get("model_name") or "") if isinstance(request.params, dict) else ""
        if not self._has_valid_model_config(_req_model):
            yield AgentResponseChunk(
                request_id=request.request_id,
                channel_id=request.channel_id,
                payload={"event_type": "chat.error", "error": "模型未正确配置，请先配置模型信息"},
                is_complete=True,
            )
            return

        try:
            await self._sync_rsi_session_harness(request)
        except Exception as exc:
            logger.exception("RSI Harness 会话同步失败，返回聊天错误帧")
            yield AgentResponseChunk(
                request_id=request.request_id, channel_id=request.channel_id, is_complete=True,
                payload={"event_type": "chat.error", "error_code": "rsi_harness_selection_failed", "error": str(exc)},
                metadata=request.metadata or {},
            )
            return

        session_id = request.session_id or "default"
        rid = request.request_id
        cid = request.channel_id
        query = request.params.get("query", "")
        mode = request.params.get("mode", "agent")

        # [CRON-CTX] 跨 channel 续聊：读执行 checkpointer，空上下文再回灌历史。仅 cron_*。
        # 对不上暂停工具的审批点击在这里停下，不再开一轮新的模型调用。
        if await self._block_stale_cron_permission_resume(request):
            yield AgentResponseChunk(
                request_id=request.request_id,
                channel_id=request.channel_id,
                payload={
                    "event_type": "chat.error",
                    "error": self._STALE_CRON_PERMISSION_TEXT,
                },
                is_complete=True,
            )
            return
        elif str(session_id).startswith("cron_"):
            # 普通续聊：与审批续跑共享空上下文恢复（docstring 已声明覆盖续聊）。
            await self._recover_cron_session_context(
                session_id, str(rid or ""),
            )

        token_trace_sid = _LLM_TRACE_SESSION_ID.set(session_id)
        token_log_sid = set_log_session_id(request.session_id)
        token_trace_rid = _LLM_TRACE_REQUEST_ID.set(rid or "")
        token_trace_iter = _LLM_TRACE_ITERATION.set(0)
        token_trace_model = _LLM_TRACE_MODEL_NAME.set(
            getattr(self, "_model", None) and getattr(self._model, "model_config", None)
            and getattr(self._model.model_config, "model_name", "") or ""
        )
        from jiuwenswarm.gateway.cron.enterprise_gate import extract_routing_triple

        from jiuwenswarm.agents.harness.common.tools.deepresearch.materials import context_from_request
        material_context = context_from_request(
            request.params,
            scope="|".join(
                str(v or "") for v in (request.service_id, request.workspace_key, request.agent_id, session_id)
            ),
            output_dir=self._deepresearch_artifact_output_dir(request.params.get("project_dir")),
        )
        self._current_request_route = {
            "materials_context": material_context,
            "deepresearch_followup": deepresearch_followup,
            "session_id": session_id,
            "request_id": rid or "",
            "channel_id": cid or "",
            "resource_id": extract_routing_triple(request.metadata, request.params)[1] or "",
            "output_dir": self._deepresearch_artifact_output_dir(
                inputs.get("workspace_dir") or inputs.get("project_dir")
            ),
        }

        # Team 模式处理
        if mode in ("team", "team.plan", "code.team"):
            from jiuwenswarm.server.runtime.agent_adapter.team_helpers import process_team_message_stream

            team_context_tokens = self._bind_runtime_cron_context(
                channel_id=request.channel_id,
                session_id=request.session_id,
                metadata=request.metadata,
                request_id=request.request_id,
                mode=mode,
                project_dir=(
                    request.params.get("project_dir")
                    if isinstance(request.params, dict)
                    else None
                ),
                params=request.params if isinstance(request.params, dict) else None,
                request=request,
            )
            set_perf_summary_context(
                getattr(self, "_request_summary_rail", None),
                channel_id=request.channel_id or "",
                session_id=request.session_id or "",
                request_id=request.request_id or "",
                mode=mode,
            )
            perf_summary_status = "ok"
            team_image_files_token = None
            try:
                resolved_model = self._resolve_model_for_request(request)
                self._apply_model_to_react_agent(resolved_model)
                inputs = _prepare_multimodal_image_inputs(request, inputs)
                enable_read_image_multimodal = self._native_image_input_enabled(
                    self._config_cache,
                    resolved_model,
                )
                image_tool_fallback_notice = _build_image_tool_fallback_notice(
                    request,
                    enable_read_image_multimodal=enable_read_image_multimodal,
                    model=resolved_model,
                    query=inputs.get("query") if isinstance(inputs.get("query"), str) else None,
                )
                from jiuwenswarm.agents.harness.common.multimodal import (
                    set_current_multimodal_image_files,
                    store_current_multimodal_image_files_on_agent,
                )

                image_files = inputs.pop("_multimodal_image_files", []) or []
                team_image_files_token = set_current_multimodal_image_files(image_files)
                store_current_multimodal_image_files_on_agent(self._instance, image_files)
                if image_tool_fallback_notice is not None:
                    yield AgentResponseChunk(
                        request_id=rid,
                        channel_id=cid,
                        payload=image_tool_fallback_notice,
                        is_complete=False,
                    )
                resolved_language = self._resolve_runtime_language()
                resolved_channel = str(cid or self._resolve_prompt_channel(session_id) or "web").strip() or "web"
                if self._runtime_prompt_rail:
                    self._runtime_prompt_rail.set_model_name(self._resolve_model_name())
                    self._runtime_prompt_rail.set_mode(mode)
                    self._runtime_prompt_rail.set_session_id(session_id)
                # Offload git/subprocess + file write like the configure path so
                # streaming turns do not stall the Worker event loop (/health).
                self._schedule_runtime_state_write(
                    mode=mode,
                    language=resolved_language,
                    channel=resolved_channel,
                    session_id=session_id,
                    project_dir=inputs.get("project_dir")
                    or inputs.get("cwd")
                    or self._project_dir
                    or self._workspace_dir,
                )

                from jiuwenswarm.server.runtime.tenant_agent_pool import TenantAgentPool

                _tenant_agent_id, _tenant_service_id, workspace_key = (
                    TenantAgentPool.extract_ids(request)
                )
                team_stream_kwargs = {
                    "config_base": self._config_base_cache,
                    "sessions_root": resolve_tenant_sessions_dir(
                        workspace_key,
                        service_id=_tenant_service_id,
                        agent_id=_tenant_agent_id,
                    ),
                }
                if (
                    evolution_slash_command_name(str(inputs.get("query") or ""))
                    == "evolve_rebuild"
                ):
                    team_stream_kwargs["rebuild_skill"] = (
                        self.generate_evolution_merge_version
                    )
                async for chunk in process_team_message_stream(
                    request,
                    inputs,
                    self._instance,
                    image_files=image_files,
                    **team_stream_kwargs,
                ):
                    maybe_mark_answer_first_byte(getattr(chunk, "payload", None))
                    yield chunk
            except asyncio.CancelledError:
                perf_summary_status = "cancelled"
                raise
            except Exception:
                perf_summary_status = "error"
                raise
            finally:
                finalize_perf_summary_request(request.request_id, status=perf_summary_status)
                clear_perf_summary_context(
                    getattr(self, "_request_summary_rail", None),
                    session_id=session_id,
                    request_id=request.request_id,
                )
                _reset_runtime_cron_context(
                    team_context_tokens,
                    suppress_errors=True,
                )
                _LLM_TRACE_SESSION_ID.reset(token_trace_sid)
                reset_log_session_id(token_log_sid)
                _LLM_TRACE_REQUEST_ID.reset(token_trace_rid)
                _LLM_TRACE_ITERATION.reset(token_trace_iter)
                _LLM_TRACE_MODEL_NAME.reset(token_trace_model)
                if team_image_files_token is not None:
                    from jiuwenswarm.agents.harness.common.multimodal import (
                        reset_current_multimodal_image_files,
                    )

                    reset_current_multimodal_image_files(team_image_files_token)
            return

        # Auto-Harness 模式处理
        if mode == "auto_harness":
            set_perf_summary_context(
                getattr(self, "_request_summary_rail", None),
                channel_id=request.channel_id or "",
                session_id=request.session_id or "",
                request_id=request.request_id or "",
                mode=mode,
            )
            perf_summary_status = "ok"
            try:
                if self._auto_harness_service is None:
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
                        eternal_conversation_enabled=_resolve_eternal_conversation_enabled(
                            request.params
                        ),
                        interaction_resume=_is_eternal_interaction_resume(request.params),
                        interactive_ask=_extract_request_interactive_ask(request),
                        request_system_prompt=_extract_request_system_prompt(request),
                        files=(
                            request.params.get("files")
                            if isinstance(request.params, dict) else None
                        ),
                    )
                )

                activate_response = request.params.get("activate_response")
                if isinstance(activate_response, dict):
                    async for chunk in self._auto_harness_service.resume_activate(
                        session_id, rid, cid, activate_response
                    ):
                        maybe_mark_answer_first_byte(getattr(chunk, "payload", None))
                        yield chunk
                else:
                    resolved_model = self._resolve_model_for_request(request)
                    if self._auto_harness_service.is_activate_only_request(request, query):
                        async for chunk in self._auto_harness_service.run_activate_only(
                            request, session_id, rid, query, model=resolved_model
                        ):
                            maybe_mark_answer_first_byte(getattr(chunk, "payload", None))
                            yield chunk
                    elif self._auto_harness_service.is_implement_only_request(request, query):
                        async for chunk in self._auto_harness_service.run_implement_only(
                            request, session_id, rid, query, model=resolved_model
                        ):
                            maybe_mark_answer_first_byte(getattr(chunk, "payload", None))
                            yield chunk
                    else:
                        async for chunk in self._auto_harness_service.run(
                            request, session_id, rid, query=query, model=resolved_model
                        ):
                            maybe_mark_answer_first_byte(getattr(chunk, "payload", None))
                            yield chunk
            except asyncio.CancelledError:
                perf_summary_status = "cancelled"
                raise
            except Exception:
                perf_summary_status = "error"
                raise
            finally:
                finalize_perf_summary_request(request.request_id, status=perf_summary_status)
                clear_perf_summary_context(
                    getattr(self, "_request_summary_rail", None),
                    session_id=session_id,
                    request_id=request.request_id,
                )
                _LLM_TRACE_SESSION_ID.reset(token_trace_sid)
                reset_log_session_id(token_log_sid)
                _LLM_TRACE_REQUEST_ID.reset(token_trace_rid)
                _LLM_TRACE_ITERATION.reset(token_trace_iter)
                _LLM_TRACE_MODEL_NAME.reset(token_trace_model)
            return

        # 拦截斜杠命令 / 结构化 command.goal
        goal_stream_request = False
        goal_snapshot: dict[str, Any] | None = None
        goal_action: str | None = None
        pending_goal_op: dict[str, Any] | None = None
        attach_goal_request = _wants_attach_goal(request.params)
        # Structured command.goal set/resume (Web/TUI): same attach→set→read path.
        # Plain chat text "/goal ..." is NOT parsed here for Web — only TUI slash.
        pending_goal_op = _structured_goal_op_from_request(request)
        if _should_parse_tui_goal_slash(
            pending_goal_op=pending_goal_op,
            attach_goal_request=attach_goal_request,
            channel_id=request.channel_id,
            query=query,
        ):
            intent = _parse_goal_slash_intent(query)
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
            followup_prompt = _extract_followup_prompt(slash_result)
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
        had_reasoning_output = False
        visible_text_since_last_final = False
        # Survives tool_call resets of visible_text_since_last_final; used by the
        # stream-end reasoning-only fallback so pre-tool deltas are not forgotten.
        had_visible_text_ever = False
        segment_streamed_text = ""
        accumulated_text = ""
        accumulated_reasoning = ""
        had_assistant_output = False
        emitted_terminal_chat_final = False
        # cron_* 续聊/审批：delta 若丢帧，仍靠 chat.final 落 PG / live mirror。
        preserve_cron_final = str(session_id or "").startswith("cron_")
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
        emitted_ask_user_questions: dict[str, str] = {}
        accounted_deepresearch_usage_ids: set[str] = set()
        approved_plan_exit_tool_call_id = _approved_plan_exit_resume_tool_call_id(
            request.params
        )
        saw_approved_plan_exit_result = False

        def should_skip_duplicate_ask_user(parsed: dict | None) -> bool:
            return self._dedupe_ask_user_card(
                parsed,
                emitted_ask_user_request_ids,
                emitted_ask_user_questions,
            )

        first_byte_marked = False
        first_answer_marked = False

        def _mark_first_byte_once() -> None:
            nonlocal first_byte_marked
            if first_byte_marked:
                return
            first_byte_marked = True
            mark_request_first_byte()

        def _mark_first_answer_once() -> None:
            nonlocal first_answer_marked
            if first_answer_marked:
                return
            first_answer_marked = True
            mark_request_first_answer()

        # --- 监控汇总流内分段（#6745）---
        # 思考段 = chat.reasoning 起点 → 下一个可见输出事件；消息生成段 =
        # chat.delta 起点 → chat.final；空窗 = 相邻事件间隔且两端均无 LLM/工具
        # 在途（近似"框架处理间隙"）。全部 first-class 进 perf accumulator。
        _stream_prev_ts: float | None = None
        _stream_prev_in_flight = False
        _thinking_open_ts: float | None = None
        _msg_open_ts: float | None = None

        def _note_stream_metrics(event_type: str, payload: dict[str, Any]) -> None:
            nonlocal _stream_prev_ts, _stream_prev_in_flight
            nonlocal _thinking_open_ts, _msg_open_ts
            now = time.monotonic()
            # 在途判定：hook 任务与本流任务不共享 ContextVar，rail 的在途
            # 计数落在共享 accumulator 上，这里以它为准（ContextVar 仅兜底）。
            try:
                llm_ctx_active = bool(get_current_llm_call()[0])
            except Exception:
                llm_ctx_active = False
            in_flight = llm_ctx_active or has_request_in_flight(rid)
            if (
                _stream_prev_ts is not None
                and not in_flight
                and not _stream_prev_in_flight
            ):
                record_stream_metric(
                    rid, "gap", duration_ms=(now - _stream_prev_ts) * 1000.0
                )
            _stream_prev_ts = now
            _stream_prev_in_flight = in_flight
            if event_type == "chat.reasoning":
                if _thinking_open_ts is None:
                    _thinking_open_ts = now
            elif event_type in ("chat.delta", "chat.final", "chat.tool_call", "chat.error"):
                if _thinking_open_ts is not None:
                    record_stream_metric(
                        rid,
                        "thinking",
                        duration_ms=(now - _thinking_open_ts) * 1000.0,
                    )
                    _thinking_open_ts = None
            if event_type == "chat.delta":
                if _msg_open_ts is None:
                    _msg_open_ts = now
            elif event_type == "chat.final":
                if _msg_open_ts is not None:
                    record_stream_metric(
                        rid,
                        "msg_gen",
                        duration_ms=(now - _msg_open_ts) * 1000.0,
                    )
                    _msg_open_ts = None
            if event_type in ("chat.error", ERROR_EVENT_TYPE):
                record_stream_metric(rid, "chat_error")
            if event_type == "chat.ask_user_question":
                record_stream_metric(rid, "ask_emitted")
            if event_type == "context.usage":
                window = (
                    payload.get("context_window")
                    if isinstance(payload, dict)
                    else None
                )
                limit_tokens = window.get("limit_tokens") if isinstance(window, dict) else None
                occupancy = window.get("occupancy_rate") if isinstance(window, dict) else None
                if limit_tokens is None and isinstance(payload, dict):
                    limit_tokens = payload.get("context_max")
                if occupancy is None and isinstance(payload, dict):
                    try:
                        rate = float(payload.get("rate") or 0.0)
                        occupancy = rate / 100.0 if rate > 1.0 else rate
                    except (TypeError, ValueError):
                        occupancy = None
                record_stream_context_usage(
                    rid, limit_tokens=limit_tokens, occupancy_rate=occupancy
                )

        def note_chat_payload(payload: dict[str, Any]) -> dict[str, Any]:
            nonlocal had_assistant_output, emitted_terminal_chat_final
            nonlocal saw_approved_plan_exit_result, had_reasoning_output
            nonlocal visible_text_since_last_final, segment_streamed_text
            nonlocal has_streamed_content, had_visible_text_ever
            nonlocal emitted_chat_error, demoted_final_after_error_count
            # Frames mirrored from a child stream (subagent / skill node) must
            # not reset the parent's streamed-content flags or stamp the
            # parent's first-byte / first-answer marks.
            if _is_foreign_stream_source(payload):
                return payload
            event_type = payload.get("event_type")
            # ⑦ error 后 final 出站守卫：error 终态帧已终结本轮，后续 chat.final
            # 不得再作为终态帧出站（前端会把 error 气泡覆盖成正常结束气泡）。
            # 降级为 chat.system_notice，content 原样保留作提示文本。
            # 错误帧口径与下方 record_stream_metric 一致：execution.error 与
            # chat.error 同为本轮终态错误（前端 useWebSocket 同样按终态消费）。
            if event_type in ("chat.error", ERROR_EVENT_TYPE):
                emitted_chat_error = True
                # A terminal error ends this round's visible content as
                # surely as a chat.final does — reset the stamped content
                # provenance as well: the regular resets (stream-end
                # synthesize / accumulated flush) are both suppressed once
                # the error flag is set, and a session-scoped adapter must
                # not leak the stale kind into the next round.
                self._stream_content_run_kind = None
            elif event_type == "chat.final" and emitted_chat_error:
                payload = dict(payload)
                payload["event_type"] = "chat.system_notice"
                event_type = "chat.system_notice"
                demoted_final_after_error_count += 1
                # 降级点必须留痕（request_id + 次数）：本守卫修的正是
                # "终态被覆盖"这类难排查问题，静默改写会让同类线上异常
                # 无从取证。
                logger.info(
                    "[error-final-guard] request_id=%s demoted chat.final to "
                    "chat.system_notice after terminal error (count=%d)",
                    rid,
                    demoted_final_after_error_count,
                )
            # 监控汇总流内分段（#6745）：在 first_byte 标记同一收口点记录
            try:
                _note_stream_metrics(str(event_type or ""), payload)
            except Exception:
                pass
            if event_type == "chat.reasoning":
                had_reasoning_output = True
            if event_type == "chat.tool_call":
                # New tool round: forget prior-segment deltas / has_streamed so
                # post-tool answer drain can rescue empty streams, without
                # inheriting pre-tool llm_output flags that force a re-drain.
                # had_visible_text_ever is intentionally not cleared — terminal
                # fallback still needs to know the user already saw pre-tool text.
                segment_streamed_text = ""
                has_streamed_content = False
                visible_text_since_last_final = False
            if (
                event_type == "chat.delta"
                and str(payload.get("content") or "").strip()
            ):
                segment_streamed_text += str(payload.get("content") or "")
                visible_text_since_last_final = True
                had_visible_text_ever = True
            elif event_type == "chat.final":
                visible_text_since_last_final = False
                # Do not clear segment_streamed_text on empty trailer finals.
                # Drain clears final content before note; wiping segment here
                # makes a subsequent check miss already-streamed llm_output and
                # re-emit the same body (history/front show the reply twice).
                # Segment resets on tool_call / next invocation instead.
            is_plan_exit_result = (
                event_type == "chat.tool_result"
                and str(payload.get("tool_name") or "") == "exit_plan_mode"
            )
            if (
                approved_plan_exit_tool_call_id
                and is_plan_exit_result
                and str(payload.get("tool_call_id") or "")
                == approved_plan_exit_tool_call_id
            ):
                saw_approved_plan_exit_result = True
            # first_byte: first history-visible assistant event (matches history.jsonl).
            if event_type in (
                "chat.delta",
                "chat.final",
                "chat.tool_call",
                "chat.reasoning",
            ):
                _mark_first_byte_once()
            # first_answer: first answer token only.
            if event_type in ("chat.delta", "chat.final"):
                _mark_first_answer_once()
            if event_type in ("chat.delta", "chat.reasoning", "chat.final"):
                had_assistant_output = True
            if event_type == "chat.final":
                emitted_terminal_chat_final = True
            # Persist goal-completed cards at the stream yield choke point so
            # every goal.updated path (typed chunk / dict chunk) is covered once
            # without touching the pure payload parser.
            if event_type == GOAL_UPDATED_EVENT_TYPE:
                goal_obj = payload.get("goal")
                _schedule_goal_completed_history_if_needed(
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
            workspace_dir=inputs.get("workspace_dir"),
            project_dir=(request.params.get("project_dir") if isinstance(request.params, dict) else None),
            params=request.params if isinstance(request.params, dict) else None,
            request=request,
        )
        token_cid = None
        token_perm = None
        token_perm_sid = None
        token_perm_agent = None
        request_env_tokens = None
        session_active = False
        session_task_registered = False
        perf_context_initialized = False
        perf_usage_fallback: dict[str, int] | None = None
        initialization_complete = False
        stream_consumer_cancelled = False
        image_files_token = None
        _run_span: Any = None
        _debug_logger = None
        _debug_trace_token = None  # reset token for the ContextVar-bound logger
        interaction_stream = None
        interaction_stream_abort = True
        error_terminal_stop = False
        perf_summary_status = "ok"
        emitted_chat_error = False
        hitl_pending_stream = False
        # CR-12413-002：ask_user 卡是否仍在等作答。与 hitl_pending_stream
        # （本轮出过卡，粘性、驱动 invocation_paused 收尾帧）正交：resume
        # 确认（suppress True→False 跳变）即复位。错误终态停流豁免与 finally
        # abort 抑制都改用它——resume 后的错误终态帧必须停流终止 run
        # （#8387 锁泄漏），而卡在飞时 abort 必须抑制。不能用
        # suppress_stream_after_hitl 判定：卡片 yield 在其置位之前，
        # GeneratorExit 打在卡片 yield 点时 finally 看到 False → abort 误清
        # 中断，破坏 HITL 暂停保留。
        awaiting_hitl_answer = False
        try:
            self._runtime_cron_tool_context.remember_current_binding()
            token_cid = TOOL_PERMISSION_CHANNEL_ID.set((request.channel_id or "").strip())
            token_perm = setup_permission_context(request)
            token_perm_sid = setup_permissions_session_scope(
                session_id,
                sessions_root=_permissions_sessions_dir_for_request(request),
            )
            self._remember_permission_routing(request=request)
            if not is_enterprise():
                self._refresh_standard_agent_permissions_body(request)
            token_perm_agent = self._bind_agent_permissions_base()
            await self._maybe_apply_pending_reload()
            self._update_permission_rail(self._config_base_cache)
            # 按请求选择模型（企业配置已在 create_instance 合并）
            resolved_model = self._resolve_model_for_request(request)
            self._apply_model_to_react_agent(resolved_model)
            model_name = str(
                getattr(resolved_model.model_config, "model_name", "") or ""
            ).strip()
            self._apply_request_context_window(
                request, session_id, model_name=model_name
            )
            model_refs = [
                ref
                for ref, keys in self._model_identity_to_keys.items()
                if any(self._model_cache.get(key) is resolved_model for key in keys)
            ]
            request_metadata = (
                dict(request.metadata) if isinstance(request.metadata, dict) else {}
            )
            model_ref = model_refs[0] if len(model_refs) == 1 else ""
            model_keys = (
                self._model_identity_to_keys.get(model_ref, [])
                if model_ref
                else []
            )
            model_identity_available = (
                len(model_refs) == 1
                and len(model_keys) == 1
                and self._model_cache.get(model_keys[0]) is resolved_model
            )
            if not model_identity_available:
                logger.warning(
                    "[JiuWenSwarmDeepAdapter] selected model identity unavailable "
                    "for SkillTurbo resume: "
                    "model_name=%s refs=%s owners=%s",
                    model_name,
                    len(model_refs),
                    len(model_keys),
                )
            else:
                request_metadata[_SKILL_TURBO_MODEL_IDENTITY_KEY] = {
                    "model_name": model_name,
                    "model_ref": model_ref,
                }
            request_env_tokens = self._bind_request_env_overlay()
            self._mark_session_active(session_id)
            session_active = True
            self._register_session_agent_task(session_id)
            session_task_registered = True
            set_perf_summary_context(
                getattr(self, "_request_summary_rail", None),
                channel_id=request.channel_id or "",
                session_id=request.session_id or "",
                request_id=request.request_id or "",
                mode=mode,
                requested_report_type=requested_report_type,
                deepresearch_followup=deepresearch_followup,
            )
            perf_context_initialized = True
            initialization_complete = True
            await self._update_runtime_config(
                self._RuntimeConfig(
                    session_id=session_id,
                    mode=mode,
                    request_id=request.request_id,
                    channel_id=request.channel_id,
                    request_metadata=request_metadata,
                    trusted_dirs=inputs.get("trusted_dirs"),
                    cwd=inputs.get("cwd"),
                    workspace=inputs.get("workspace_dir"),
                    project_dir=inputs.get("project_dir"),
                    supports_user_interaction=inputs.get(
                        "supports_user_interaction", True
                    ),
                    eternal_conversation_enabled=_resolve_eternal_conversation_enabled(
                        request.params
                    ),
                    interaction_resume=_is_eternal_interaction_resume(request.params),
                    interactive_ask=_extract_request_interactive_ask(request),
                    request_system_prompt=_extract_request_system_prompt(request),
                    files=(
                        request.params.get("files")
                        if isinstance(request.params, dict) else None
                    ),
                )
            )
            direct_path_eligible = self._is_stream_rewrite_fast_path_eligible(
                request,
                pending_goal_op=pending_goal_op,
                attach_goal_request=attach_goal_request,
                goal_stream_request=goal_stream_request,
            )
            html_followup_result = None
            if direct_path_eligible:
                html_followup_result = (
                    await self._run_deepresearch_rewrite_html_transaction(
                        query,
                        session_id=session_id,
                    )
                )
            if html_followup_result is not None:
                if html_followup_result.status != "completed":
                    perf_summary_status = "error"
                for chunk in _rewrite_html_followup_chunks(
                    html_followup_result,
                    request_id=rid,
                    channel_id=cid,
                ):
                    yield chunk
                yield AgentResponseChunk(
                    request_id=rid,
                    channel_id=cid,
                    payload=None,
                    is_complete=True,
                )
                interaction_stream_abort = False
                return

            if direct_path_eligible:
                fast_path_result = (
                    await self._run_deepresearch_rewrite_fast_path_transaction(
                        query,
                        session_id=session_id,
                        request_id=rid,
                    )
                )
                if fast_path_result is not None:
                    if (
                        fast_path_result.status != "completed"
                        or fast_path_result.error_code is not None
                    ):
                        perf_summary_status = "error"
                    for chunk in _fast_path_chunks(
                        fast_path_result,
                        request_id=rid,
                        channel_id=cid,
                    ):
                        yield chunk
                    usage = _normalize_deepresearch_usage(
                        fast_path_result.usage_metadata
                    )
                    if usage is not None and usage.get("total_tokens", 0) > 0:
                        yield AgentResponseChunk(
                            request_id=rid,
                            channel_id=cid,
                            payload={
                                "event_type": "chat.usage_summary",
                                "session_id": session_id,
                                "usage": _deepresearch_usage_summary(usage),
                                "model": self._resolve_model_name(),
                            },
                            is_complete=False,
                        )
                    yield AgentResponseChunk(
                        request_id=rid,
                        channel_id=cid,
                        payload=None,
                        is_complete=True,
                    )
                    interaction_stream_abort = False
                    return
            if self._stream_event_rail is not None:
                self._stream_event_rail.reset_abort(session_id)
            inputs = dict(inputs)
            inputs = _prepare_multimodal_image_inputs(
                request,
                inputs,
            )
            enable_read_image_multimodal = self._native_image_input_enabled(
                self._config_cache,
                resolved_model,
            )
            image_tool_fallback_notice = _build_image_tool_fallback_notice(
                request,
                enable_read_image_multimodal=enable_read_image_multimodal,
                model=resolved_model,
                query=inputs.get("query") if isinstance(inputs.get("query"), str) else None,
            )
            if image_tool_fallback_notice is not None:
                yield AgentResponseChunk(
                    request_id=rid,
                    channel_id=cid,
                    payload=image_tool_fallback_notice,
                    is_complete=False,
                )
            from jiuwenswarm.agents.harness.common.multimodal import (
                set_current_multimodal_image_files,
                store_current_multimodal_image_files_on_agent,
            )

            image_files = inputs.pop("_multimodal_image_files", []) or []
            image_files_token = set_current_multimodal_image_files(image_files)
            # ContextVar 不跨「请求协程 → agent 任务」边界，镜像到 DeepAgent 实例跨边界读。
            store_current_multimodal_image_files_on_agent(self._instance, image_files)
            # Resolve debug-trace settings early: its otel_enabled drives the
            # OTel force-enable below. Best-effort (config read never raises).
            from jiuwenswarm.server.runtime.debug_trace.config import (
                resolve_debug_trace_settings,
            )
            from jiuwenswarm.server.runtime.debug_trace.paths import (
                resolve_debug_trace_mode,
            )
            _debug_trace_mode = resolve_debug_trace_mode(
                mode,
                getattr(request, "_original_mode", None),
            )
            _dbg_settings = resolve_debug_trace_settings(
                mode=_debug_trace_mode,
                request_debug=bool(inputs.get("_request_debug")),
            )
            # Sync single-agent / coding-agent observability with current config
            # before running.
            from openjiuwen.harness.observability import (
                close_agent_run_span,
                open_agent_run_span,
            )
            from jiuwenswarm.agents.harness.agent_observability import (
                sync_agent_observability,
            )
            sync_agent_observability(force=_dbg_settings.otel_enabled)
            _run_span = open_agent_run_span(
                session_id=session_id,
                request_id=rid,
                mode=_resolve_observability_mode(request.params),
            )
            _otel_trace_id = ""
            _otel_span_id = ""
            if _run_span is not None:
                try:
                    _span_ctx = _run_span.root_span.get_span_context()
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
                        file_path=debug_trace_file(_debug_trace_mode, session_id),
                        mode=_debug_trace_mode,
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

            async def _yield_runtime_accepted() -> AsyncIterator[AgentResponseChunk]:
                yield AgentResponseChunk(
                    request_id=rid,
                    channel_id=cid,
                    payload={"event_type": "runtime.accepted", "request_id": rid},
                    is_complete=False,
                )
                # Input accepted but the output lease belongs to another
                # stream: this frame ends only the current request and must
                # not claim the invocation terminal state, otherwise upstream
                # treats the still-running segment as completed.
                yield AgentResponseChunk(
                    request_id=rid,
                    channel_id=cid,
                    payload={
                        "event_type": "chat.invocation_ack",
                        "ack_only": True,
                        "accepted_request_id": rid,
                    },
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
                _record_goal_set_history_if_needed(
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
                _record_goal_set_history_if_needed(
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
                # Idle → become the reader; busy → inject and accept.
                # Interrupt resumes (permission/confirm/ask-user) must send_input
                # even when Goal already holds the output lease.
                interaction_stream = await self._instance.attach_output()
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
                await self._instance.send_input(
                    SendInputRequest(
                        request_id=rid,
                        inputs=inputs,
                        mode=_resolve_input_dispatch_mode(request.params),
                    )
                )
                if interaction_stream is None:
                    # The interrupted chat.send consumer releases its output
                    # lease asynchronously.  A resume arriving in that tiny
                    # window used to receive only runtime.accepted, while the
                    # original consumer had already emitted its complete frame;
                    # no client then remained to relay the resumed final reply.
                    # Give that predecessor a bounded chance to unwind before
                    # falling back to the ACK-only path for genuinely busy
                    # sessions owned by another consumer.
                    interaction_stream = await self._reattach_interrupt_output(
                        request.session_id or "default"
                    )
                if interaction_stream is None:
                    async for chunk in _yield_runtime_accepted():
                        yield chunk
                    interaction_stream_abort = False
                    return
            else:
                steal_output = self._should_steal_output_lease(
                    request.params, req_method=request.req_method
                )
                interaction_stream = await call_attach_output(
                    self._instance, steal=steal_output
                )
                if interaction_stream is None:
                    async for chunk in _yield_runtime_accepted():
                        yield chunk
                    interaction_stream_abort = False
                    return
                # Last stop before the message enters the single-agent runner
                # streaming path. ``prepare_ms`` covers everything this adapter
                # did with the turn before handing it over.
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
                await self._instance.send_input(
                    SendInputRequest(
                        request_id=rid,
                        inputs=inputs,
                        mode=_resolve_input_dispatch_mode(request.params),
                    )
                )
            run_failure: tuple[str, str] | None = None
            emitted_chat_error = False
            demoted_final_after_error_count = 0
            # TurnFinalizerRail 的 turn.complete 相对 answer 帧的先后不固定（钩子
            # 可能先于 answer 写入；原生交互输出流里钩子在流结束后触发，排在 answer
            # 之后）。契约要求它排在本回合终态帧之后：先到的暂存，终态帧出站时紧跟
            # 其后转发；后到的直接转发。至多一帧（S3 §5.2 / J12）。
            pending_turn_complete: dict[str, Any] | None = None

            def _terminal_payloads(terminal: dict[str, Any]) -> list[dict[str, Any]]:
                nonlocal pending_turn_complete
                if (
                    pending_turn_complete is None
                    or terminal.get("event_type") not in _TURN_TERMINAL_EVENT_TYPES
                ):
                    return [terminal]
                outgoing = [terminal, note_chat_payload(pending_turn_complete)]
                pending_turn_complete = None
                return outgoing
            # HITL 暂停标志：本轮有 ask_user 卡片发出时置位，收尾据此发
            # chat.invocation_paused 终结帧（而非普通完成帧），避免前端把"等待用户
            # 输入"误判为"任务完成"。镜像 vendor(clowder-ai) 的 _detect_hitl_pause。
            hitl_pending_stream = False
            # awaiting_hitl_answer 同点初始化（见函数头注释：resume 跳变复位）。
            awaiting_hitl_answer = False
            # HITL 检测到 ask_user 后，跳过后续所有 chunk（chat.final / chat.delta /
            # chat.reasoning 等），由循环后的 chat.invocation_paused 终结帧收尾。
            # 镜像 enterprise_dev 的 suppress_stream_after_hitl 机制。
            suppress_stream_after_hitl = False
            # Start of the wait for the runner's first chunk; every branch above
            # has either handed the message over or attached to a running round.
            runner_stream_started_at = time.monotonic()
            first_chunk_seen = False
            todo_close_hold = TodoCloseTextHold()
            refusal_scrub = RefusalTextScrub()

            def _take_held_chunks(hold: Any) -> list[AgentResponseChunk]:
                """下发挂起的外层正文。drop 过的块不在这里。"""
                nonlocal emitted_terminal_chat_final, has_streamed_content
                payloads = hold.take()
                if not payloads:
                    return []
                chunks: list[AgentResponseChunk] = []
                boundary = self._begin_visible_chat_content(
                    stream_is_user_originated
                )
                if boundary is not None:
                    chunks.append(AgentResponseChunk(
                        request_id=rid,
                        channel_id=cid,
                        payload=note_chat_payload(boundary),
                        is_complete=False,
                    ))
                    emitted_terminal_chat_final = False
                for payload in payloads:
                    chunks.append(AgentResponseChunk(
                        request_id=rid,
                        channel_id=cid,
                        payload=note_chat_payload(payload),
                        is_complete=False,
                    ))
                has_streamed_content = True
                return chunks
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
                # RESUME_SIGNAL（agent-core resume 分支）：应答已受理、重放开
                # 始——先标相位（paused → resumed），再交给 suppress 清除决策
                # （suppress 生效时该信号 chunk 会 skip，标记必须在 continue 前）。
                if getattr(chunk, "type", None) == _RESUME_SIGNAL_CHUNK_TYPE:
                    _signal_payload = getattr(chunk, "payload", None)
                    _signal_source = ""
                    if isinstance(_signal_payload, dict):
                        _signal_source = str(_signal_payload.get("source") or "")
                    self._mark_interrupt_resumed_inmemory(source=_signal_source)
                # After ask_user, skip trailing metadata until a real resume
                # chunk arrives (in-place HITL). Unknown types default to clear
                # so new SDK frames cannot re-hang the stream.
                # Only suppress is cleared (resume forwarding); hitl_pending_stream
                # stays True to drive the chat.invocation_paused end-frame.
                _suppress_before_clear = suppress_stream_after_hitl
                suppress_stream_after_hitl, _skip = _apply_hitl_suppress_clear(
                    chunk,
                    suppress_stream_after_hitl=suppress_stream_after_hitl,
                    request_id=rid,
                )
                if _suppress_before_clear and not suppress_stream_after_hitl:
                    # CR-12413-002：suppress True→False 跳变 = resume 已确认
                    # （协议化信号或首个非噪声 chunk），作答已受理、重放开始。
                    # awaiting_hitl_answer 就地复位——续跑后的错误终态帧不再
                    # 享受 HITL 豁免（否则停流被豁免 + finally abort 被同一
                    # 标记抑制，#8387 锁泄漏在 HITL 续跑路径原样重现）。
                    # hitl_pending_stream 保持粘性（invocation_paused 收尾帧
                    # 语义，见上方注释）。
                    awaiting_hitl_answer = False
                if _skip:
                    continue
                # First chunk handed back by the runner: records the time to
                # first token for this round. Hold/drop/release are internal
                # and are written before the model streams, so they must not
                # count as the first token.
                chunk_type_name = str(getattr(chunk, "type", "") or "")
                internal_hold = is_todo_close_control(chunk_type_name) or is_refusal_scrub_control(
                    chunk_type_name
                )
                if not first_chunk_seen and not internal_hold:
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
                if _debug_logger is not None:
                    # Chunks mirrored from a child stream are captured under
                    # their own source; feeding them here would duplicate them
                    # in the parent run's "main" section.
                    if not _is_foreign_stream_source(getattr(chunk, "payload", None)):
                        _debug_logger.feed(chunk)
                    # Surface run-level terminal failures (model/task_failed,
                    # error answer) on the /debug run-end status instead of a
                    # blanket "ok"; recoverable tool_result errors stay "ok".
                    if run_failure is None:
                        run_failure = _run_failure(chunk)
                if not (hasattr(chunk, "type") and hasattr(chunk, "payload")):
                    parsed = _parse_stream_chunk(chunk)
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
                        if _is_ask_user_payload(parsed):
                            hitl_pending_stream = True
                            # 卡片 yield 前置位（GeneratorExit 安全，见函数头注释）。
                            awaiting_hitl_answer = True
                            await self._commit_hitl_pause_before_card(session_id, rid)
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
                        if parsed.get("event_type") == "chat.error":
                            emitted_chat_error = True
                        for _payload in _terminal_payloads(note_chat_payload(parsed)):
                            yield AgentResponseChunk(
                                request_id=rid,
                                channel_id=cid,
                                payload=_payload,
                                is_complete=False,
                            )
                        if _is_request_terminal_error_frame(
                            parsed,
                            raw_payload=getattr(chunk, "payload", chunk),
                        ) and not awaiting_hitl_answer:
                            # ⑨ 错误终态默认停：错误帧出站即
                            # 请求级终态，停止消费；finally close(abort_active_round=True)
                            # 终止错误帧后仍续跑的 run，外层随之释放请求级 MCP 生命周期锁。
                            # 豁免：HITL 卡在飞等作答（awaiting_hitl_answer，
                            # resume 确认后复位——续跑后的错误帧不再豁免）；子流
                            # 镜像帧已在 helper 内排除（父轮未终结）。
                            error_terminal_stop = True
                            logger.info(
                                "[error-terminal-stop] request_id=%s stopped consuming "
                                "after terminal error frame; round will abort on close",
                                rid,
                            )
                            break
                        if hitl_pending_stream:
                            suppress_stream_after_hitl = True
                            continue
                    continue

                chunk_type = chunk.type
                foreign_output = False
                if chunk_type == "llm_output":
                    foreign_output = _is_foreign_stream_source(chunk.payload)
                close_action = todo_close_hold.decide(
                    chunk_type, foreign=foreign_output,
                )
                scrub_content = ""
                if chunk_type == "llm_output":
                    payload = chunk.payload
                    if isinstance(payload, dict):
                        scrub_content = str(payload.get("content") or payload.get("output") or "")
                    else:
                        scrub_content = str(payload or "")
                scrub_action = refusal_scrub.decide(
                    chunk_type, foreign=foreign_output, content=scrub_content,
                )
                if close_action == "skip" or scrub_action == "skip":
                    continue
                if close_action in ("flush_skip", "flush_pass"):
                    for held_chunk in _take_held_chunks(todo_close_hold):
                        yield held_chunk
                    if close_action == "flush_skip":
                        continue
                if scrub_action in ("flush_skip", "flush_pass"):
                    for held_chunk in _take_held_chunks(refusal_scrub):
                        yield held_chunk
                    if scrub_action == "flush_skip":
                        continue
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
                    reasoning_payload = _stream_text_payload(
                        "chat.reasoning", content
                    )
                    if reasoning_payload is None:
                        continue
                    _propagate_stream_source_id(chunk.payload, reasoning_payload)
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
                    # openjiuwen llm_controller streams payload.output; SkillTurbo
                    # uses payload.content. Accept either — same as llm_reasoning.
                    content = (
                        (chunk.payload.get("content", "") or chunk.payload.get("output", ""))
                        if isinstance(chunk.payload, dict)
                        else str(chunk.payload)
                    )
                    delta_payload = _stream_text_payload("chat.delta", content)
                    if delta_payload is None:
                        continue
                    _propagate_stream_source_id(chunk.payload, delta_payload)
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
                    if close_action == "buffer":
                        todo_close_hold.push(delta_payload)
                        continue
                    if scrub_action == "buffer":
                        refusal_scrub.push(delta_payload)
                        continue
                    has_streamed_content = True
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
                        parsed = _parse_stream_chunk(
                            chunk,
                            _has_streamed_content=True,
                            _streamed_text=segment_streamed_text,
                        )
                        parsed = self._adapt_goal_intermediate_final(parsed)
                        if parsed is not None:
                            self._fill_reasoning_only_empty_final_if_needed(
                                parsed,
                                had_reasoning_output=had_reasoning_output,
                                visible_text_since_last_final=visible_text_since_last_final,
                                emitted_chat_error=emitted_chat_error,
                            )
                            for _delta in _drain_final_content_to_deltas(
                                parsed,
                                segment_streamed_text=segment_streamed_text,
                                chunk_payload=chunk.payload,
                                preserve_final_content=preserve_cron_final,
                            ):
                                yield AgentResponseChunk(
                                    request_id=rid,
                                    channel_id=cid,
                                    payload=note_chat_payload(_delta),
                                    is_complete=False,
                                )
                            if should_skip_duplicate_ask_user(parsed):
                                continue
                            if _is_ask_user_payload(parsed):
                                hitl_pending_stream = True
                                # 卡片 yield 前置位（GeneratorExit 安全，见函数头注释）。
                                awaiting_hitl_answer = True
                                await self._commit_hitl_pause_before_card(session_id, rid)
                            if parsed.get("event_type") == "chat.final":
                                self._stream_content_run_kind = None
                            if parsed.get("event_type") == "chat.error":
                                emitted_chat_error = True
                            for _payload in _terminal_payloads(note_chat_payload(parsed)):
                                yield AgentResponseChunk(
                                    request_id=rid,
                                    channel_id=cid,
                                    payload=_payload,
                                    is_complete=False,
                                )
                            if _is_request_terminal_error_frame(
                                parsed,
                                raw_payload=getattr(chunk, "payload", chunk),
                            ) and not awaiting_hitl_answer:
                                # ⑨ 错误终态默认停：错误帧出站即
                                # 请求级终态，停止消费；finally close(abort_active_round=True)
                                # 终止错误帧后仍续跑的 run，外层随之释放请求级 MCP 锁。
                                # 豁免：HITL 卡在飞等作答（awaiting_hitl_answer，
                                # resume 确认后复位）；子流镜像帧已在 helper 内排除。
                                error_terminal_stop = True
                                logger.info(
                                    "[error-terminal-stop] request_id=%s stopped consuming "
                                    "after terminal error frame; round will abort on close",
                                    rid,
                                )
                                break
                            if hitl_pending_stream:
                                suppress_stream_after_hitl = True
                                continue
                        continue
                    parsed = _parse_stream_chunk(
                        chunk,
                        _streamed_text=segment_streamed_text,
                    )
                    parsed = self._adapt_goal_intermediate_final(parsed)
                    if parsed is not None:
                        self._fill_reasoning_only_empty_final_if_needed(
                            parsed,
                            had_reasoning_output=had_reasoning_output,
                            visible_text_since_last_final=visible_text_since_last_final,
                            emitted_chat_error=emitted_chat_error,
                        )
                        for _delta in _drain_final_content_to_deltas(
                            parsed,
                            segment_streamed_text=segment_streamed_text,
                            chunk_payload=chunk.payload,
                            preserve_final_content=preserve_cron_final,
                        ):
                            yield AgentResponseChunk(
                                request_id=rid,
                                channel_id=cid,
                                payload=note_chat_payload(_delta),
                                is_complete=False,
                            )
                        if should_skip_duplicate_ask_user(parsed):
                            continue
                        if _is_ask_user_payload(parsed):
                            hitl_pending_stream = True
                            # 卡片 yield 前置位（GeneratorExit 安全，见函数头注释）。
                            awaiting_hitl_answer = True
                            await self._commit_hitl_pause_before_card(session_id, rid)
                        if parsed.get("event_type") == "chat.final":
                            self._stream_content_run_kind = None
                        if parsed.get("event_type") == "chat.error":
                            emitted_chat_error = True
                        for _payload in _terminal_payloads(note_chat_payload(parsed)):
                            yield AgentResponseChunk(
                                request_id=rid,
                                channel_id=cid,
                                payload=_payload,
                                is_complete=False,
                            )
                        if _is_request_terminal_error_frame(
                            parsed,
                            raw_payload=getattr(chunk, "payload", chunk),
                        ) and not awaiting_hitl_answer:
                            # ⑨ 错误终态默认停：错误帧出站即
                            # 请求级终态，停止消费；finally close(abort_active_round=True)
                            # 终止错误帧后仍续跑的 run，外层随之释放请求级 MCP 锁。
                            # 豁免：HITL 卡在飞等作答（awaiting_hitl_answer，
                            # resume 确认后复位）；子流镜像帧已在 helper 内排除。
                            error_terminal_stop = True
                            logger.info(
                                "[error-terminal-stop] request_id=%s stopped consuming "
                                "after terminal error frame; round will abort on close",
                                rid,
                            )
                            break
                        if hitl_pending_stream:
                            suppress_stream_after_hitl = True
                            continue
                    continue

                # Outer ReAct tool_result starts a new LLM round. Inner SkillTurbo
                # tool_results must not clear the flag or nested answers leak as chat.final.
                if chunk_type == "tool_result" and _is_outer_react_tool_result(
                    chunk.payload
                ):
                    has_streamed_content = False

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
                if chunk_type == "tool_result":
                    _account_deepresearch_sdk_usage(
                        chunk.payload,
                        request_id=rid,
                        usage_accumulator=usage_accumulator,
                        accounted_usage_ids=accounted_deepresearch_usage_ids,
                    )
                parsed = _parse_stream_chunk(
                    chunk,
                    _streamed_text=segment_streamed_text,
                    _parent_session_id=session_id,
                )
                parsed = self._adapt_goal_intermediate_final(parsed)
                if (
                    isinstance(parsed, dict)
                    and parsed.get("event_type") == TURN_COMPLETE_STREAM_TYPE
                ):
                    # 终态帧先于 answer 到达：暂存，待本回合 chat.final / 错误终态出站后再发。
                    pending_turn_complete = parsed
                    continue
                if parsed is not None:
                    self._fill_reasoning_only_empty_final_if_needed(
                        parsed,
                        had_reasoning_output=had_reasoning_output,
                        visible_text_since_last_final=visible_text_since_last_final,
                        emitted_chat_error=emitted_chat_error,
                    )
                    for _delta in _drain_final_content_to_deltas(
                        parsed,
                        segment_streamed_text=segment_streamed_text,
                        chunk_payload=getattr(chunk, "payload", None),
                        preserve_final_content=preserve_cron_final,
                    ):
                        yield AgentResponseChunk(
                            request_id=rid,
                            channel_id=cid,
                            payload=note_chat_payload(_delta),
                            is_complete=False,
                        )
                    if should_skip_duplicate_ask_user(parsed):
                        continue
                    if _is_ask_user_payload(parsed):
                        hitl_pending_stream = True
                        # 卡片 yield 前置位（GeneratorExit 安全，见函数头注释）。
                        awaiting_hitl_answer = True
                        await self._commit_hitl_pause_before_card(session_id, rid)
                    if parsed.get("event_type") == "chat.final":
                        self._stream_content_run_kind = None
                    if parsed.get("event_type") == "chat.error":
                        emitted_chat_error = True
                    for _payload in _terminal_payloads(note_chat_payload(parsed)):
                        yield AgentResponseChunk(
                            request_id=rid,
                            channel_id=cid,
                            payload=_payload,
                            is_complete=False,
                        )
                    if _is_request_terminal_error_frame(
                        parsed,
                        raw_payload=getattr(chunk, "payload", chunk),
                    ) and not awaiting_hitl_answer:
                        # ⑨ 错误终态默认停：错误帧出站即
                        # 请求级终态，停止消费；finally close(abort_active_round=True)
                        # 终止错误帧后仍续跑的 run，外层随之释放请求级 MCP 锁。
                        # 豁免：HITL 卡在飞等作答（awaiting_hitl_answer，
                        # resume 确认后复位）；子流镜像帧已在 helper 内排除。
                        error_terminal_stop = True
                        logger.info(
                            "[error-terminal-stop] request_id=%s stopped consuming "
                            "after terminal error frame; round will abort on close",
                            rid,
                        )
                        break
                    if hitl_pending_stream:
                        suppress_stream_after_hitl = True
                        continue

            # ⑨-2 错误终态停流不丢回合收尾钩子帧：turn.complete 由
            # TurnFinalizerRail 在本轮收尾写入，可能紧跟错误帧到达（错误帧
            # 先于钩子帧的到达顺序）。break 停流后给一个有界排空窗口，只捞
            # turn.complete（终态已出，由下方流末补发段排在错误终态之后
            # 出站，维持 S3 §5.2 / J12 的帧序契约）；其余残余帧照旧丢弃。
            # 窗口无论以何种方式关闭（捞到钩子帧 / 流自然结束 / 超时），
            # finally 的 abort 关流语义不变——复活续轮的新 chunk 在秒级之后
            # 才到达，窗口远小于它，锁释放路径（B_17）不受影响。
            if error_terminal_stop and pending_turn_complete is None:
                try:
                    async with asyncio.timeout(
                        _ERROR_TERMINAL_TURN_COMPLETE_DRAIN_SECONDS
                    ):
                        async for drain_chunk in interaction_stream:
                            drain_parsed = _parse_stream_chunk(
                                drain_chunk,
                                _parent_session_id=session_id,
                            )
                            if (
                                isinstance(drain_parsed, dict)
                                and drain_parsed.get("event_type")
                                == TURN_COMPLETE_STREAM_TYPE
                            ):
                                pending_turn_complete = drain_parsed
                                logger.info(
                                    "[error-terminal-stop] request_id=%s caught "
                                    "turn.complete in drain window",
                                    rid,
                                )
                                break
                except TimeoutError:
                    logger.info(
                        "[error-terminal-stop] request_id=%s turn.complete drain "
                        "window timed out; residual frames dropped",
                        rid,
                    )

            if run_failure is not None and not emitted_chat_error:
                error_type, error_message = run_failure
                # 统一构造器兜底补 code（image_url unsafe 等已知分型），避免这里
                # 裸 chat.error 丢结构化错误码、前端落到 unknown / OA.05000090。
                error_event = build_chat_error_event({}, error_message)
                error_event["error_type"] = error_type
                for _payload in _terminal_payloads(note_chat_payload(error_event)):
                    yield AgentResponseChunk(
                        request_id=rid,
                        channel_id=cid,
                        payload=_payload,
                        is_complete=False,
                    )
                emitted_chat_error = True

            # 守卫用 suppress_stream_after_hitl（当前是否处于 HITL 抑制中）：
            # ask_user 暂停中为 True 跳过；in-place 续跑后为 False 放行（此时
            # 轮次已正常完成/取消，flush 与合成 final 必须发出，否则前端悬挂）。
            # hitl_pending_stream 只反映"本轮出过 ask_user 卡片"，不随续跑复位。
            if not suppress_stream_after_hitl:
                for held_chunk in _take_held_chunks(todo_close_hold):
                    yield held_chunk
                for held_chunk in _take_held_chunks(refusal_scrub):
                    yield held_chunk
            if accumulated_text and not suppress_stream_after_hitl and not emitted_chat_error:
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
                for _payload in _terminal_payloads(note_chat_payload(flush_payload)):
                    yield AgentResponseChunk(
                        request_id=rid,
                        channel_id=cid,
                        payload=_payload,
                        is_complete=False,
                    )
            if accumulated_reasoning and not suppress_stream_after_hitl:
                yield AgentResponseChunk(
                    request_id=rid,
                    channel_id=cid,
                    payload=note_chat_payload({"event_type": "chat.reasoning", "content": accumulated_reasoning}),
                    is_complete=False,
                )

            # pause→clear (and similar): round cancelled, iterator ends without
            # a model chat.final. Synthesize a real final so the frontend can
            # stopStreaming; do not demote.
            # HITL 暂停中（suppress 未清除）跳过合成 final：由循环后的
            # chat.invocation_paused 终结帧收尾，避免 relayclaw sidecar 提前关闭
            # FrameQueue 导致 recoverable_pause 丢失；in-place 续跑后 suppress 已
            # 清除，轮次完成/取消时必须合成 final 让前端 stopStreaming。
            if not suppress_stream_after_hitl and self._should_emit_stream_end_chat_final(
                had_assistant_output=had_assistant_output,
                emitted_terminal_chat_final=emitted_terminal_chat_final,
                emitted_chat_error=emitted_chat_error,
            ):
                self._stream_content_run_kind = None
                fallback_content = ""
                if saw_approved_plan_exit_result and not had_assistant_output:
                    fallback_content = self._plan_exit_fallback_content()
                # Reasoning-only models (e.g. glm-5.2) may emit chat.reasoning with
                # empty answer content. Non-team hosts skip empty chat.final for
                # bubble text — fill a short stable reply so the UI is not blank.
                # Use had_visible_text_ever (not visible_text_since_last_final): the
                # latter is cleared on tool_call, which would wrongly inject the
                # "no visible reply" text after pre-tool deltas + post-tool reasoning.
                fallback_content = _apply_reasoning_only_empty_reply_fallback(
                    has_streamed_content=had_visible_text_ever,
                    had_reasoning_output=had_reasoning_output,
                    fallback_content=fallback_content,
                    reasoning_only_fallback=self._reasoning_only_empty_reply_fallback(),
                    emitted_chat_error=emitted_chat_error,
                )
                if str(fallback_content or "").strip():
                    for _delta in _iter_delta_for_unstreamed_final(
                        content=fallback_content,
                        chunk_payload=None,
                    ):
                        yield AgentResponseChunk(
                            request_id=rid,
                            channel_id=cid,
                            payload=note_chat_payload(_delta),
                            is_complete=False,
                        )
                    # Body already on delta; keep final empty to avoid RelayClaw
                    # computeFinalTextDelta appending a duplicate copy — except
                    # cron_* which needs final as history/live fallback.
                    if not preserve_cron_final:
                        fallback_content = ""
                for _payload in _terminal_payloads(note_chat_payload({
                    "event_type": "chat.final",
                    "content": fallback_content,
                })):
                    yield AgentResponseChunk(
                        request_id=rid,
                        channel_id=cid,
                        payload=_payload,
                        is_complete=False,
                    )

            # 终态帧先于 turn.complete 出站时（如模型调用失败的 task_failed 错误帧
            # 写在钩子之前），暂存帧没赶上终态帧：流末补发，仍位于错误终态之后。
            # HITL 暂停（suppress 未清除）不出：回合未结束。
            if pending_turn_complete is not None and not suppress_stream_after_hitl:
                yield AgentResponseChunk(
                    request_id=rid,
                    channel_id=cid,
                    payload=note_chat_payload(pending_turn_complete),
                    is_complete=False,
                )

            if self._skill_evolution_rail is not None:
                self._start_evolution_watcher(rid, cid, session_id)
            if self._ttse_rail is not None:
                ttse_task = asyncio.create_task(
                    self._cleanup_ttse_background_tasks(rid, session_id)
                )
                ttse_task.add_done_callback(self._on_ttse_cleanup_done)
                self._ttse_cleanup_tasks.add(ttse_task)
            if _debug_logger is not None:
                if run_failure is not None:
                    _debug_logger.end_run(
                        status="error",
                        error_type=run_failure[0],
                        error_message=run_failure[1],
                    )
                else:
                    _debug_logger.end_run(status="ok")
            # ⑨ 错误终态停流保持 abort=True：finally 的
            # close(abort_active_round=True) 负责终止错误帧出站后仍续跑的 run
            # （软停恢复耗尽路径 run 不会自然结束）；正常完成才复位。HITL 暂停
            # 分支在 CancelledError 内自行复位，不受此处影响。
            if not error_terminal_stop:
                interaction_stream_abort = False
        except asyncio.CancelledError:
            if hitl_pending_stream:
                # 调度器读到审批卡后会断开自己的流。这不是用户取消：
                # 暂停中的工具调用留在原会话，等 cron_* 上的审批回复续跑同一条命令。
                interaction_stream_abort = False
                stream_consumer_cancelled = False
                logger.info(
                    "[JiuWenSwarmDeepAdapter] 流式消费者在工具审批暂停后断开，保留中断: "
                    "request_id=%s session_id=%s",
                    rid,
                    session_id,
                )
                if _debug_logger is not None:
                    _debug_logger.end_run(status="ok")
            else:
                perf_summary_status = "cancelled"
                stream_consumer_cancelled = initialization_complete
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
                self._revoke_main_skill_authorization(
                    session_id,
                    reason="task_cancelled",
                )
            raise
        except Exception as exc:
            perf_summary_status = "error"
            logger.exception("[JiuWenSwarmDeepAdapter] 流式任务异常: %s", exc)
            if _is_cross_loop_error(exc):
                # Every retry on this DeepAgent would hit the same bound object;
                # let the parent rebuild this session child on the next request.
                self._event_loop_poisoned = True
                logger.error(
                    "[JiuWenSwarmDeepAdapter] session adapter marked for rebuild after "
                    "cross-loop error: session_id=%s request_id=%s",
                    session_id,
                    rid,
                )
            if _debug_logger is not None:
                _debug_logger.end_run(status="error", error=exc)
            self._revoke_main_skill_authorization(
                session_id,
                reason="task_error",
            )
            error_event = build_chat_error_event(exc, str(exc))
            error_event["error_type"] = type(exc).__name__
            yield AgentResponseChunk(
                request_id=rid,
                channel_id=cid,
                payload=error_event,
                is_complete=False,
            )
        finally:
            active_error = sys.exc_info()[1]
            cleanup_error: BaseException | None = None
            if perf_context_initialized:
                perf_usage_fallback = snapshot_perf_summary_usage(request.request_id)
            if interaction_stream is not None:
                try:
                    # 审批卡已发出后，调度器 aclose 会以 GeneratorExit 收流，
                    # 不一定进 CancelledError 分支。这里必须保留暂停，否则
                    # abort 清掉中断，后面的 checkpoint 还会把落盘盖成“无暂停”。
                    # CR-12413-002：改用 awaiting_hitl_answer（卡在飞等作答）
                    # 而非粘性的 hitl_pending_stream——ask_user 作答复跑后
                    # 中断已消，round 错误终态时 abort 必须放行终止续跑中的
                    # run（释放会话 MCP 生命周期锁）；GeneratorExit 打在卡片
                    # yield 点时 suppress 尚未置位，也只有本标志能正确抑制
                    # abort（卡片 yield 前置位）。
                    abort_active_round = bool(interaction_stream_abort) and not bool(
                        awaiting_hitl_answer
                    )
                    if awaiting_hitl_answer and interaction_stream_abort:
                        logger.info(
                            "[JiuWenSwarmDeepAdapter] keep tool interrupt on stream close: "
                            "request_id=%s session_id=%s",
                            rid,
                            session_id,
                        )
                    await interaction_stream.close(
                        abort_active_round=abort_active_round,
                    )
                except BaseException as exc:
                    cleanup_error = exc
                    logger.warning(
                        "[JiuWenSwarmDeepAdapter] cleanup failed: "
                        "step=interaction_stream error_type=%s",
                        type(exc).__name__,
                    )
            cleanup_steps: list[tuple[str, Callable[[], None]]] = []
            if _run_span is not None:
                cleanup_steps.append(
                    ("run_span", lambda: close_agent_run_span(_run_span, session_id=session_id))
                )
            if _debug_logger is not None:
                cleanup_steps.append(("debug_logger", _debug_logger.flush))
            if _debug_trace_token is not None:
                from jiuwenswarm.server.runtime.debug_trace.context import (
                    reset_debug_trace_logger,
                    unregister_debug_trace_logger,
                )
                cleanup_steps.extend(
                    (
                        (
                            "debug_trace",
                            lambda: reset_debug_trace_logger(_debug_trace_token),
                        ),
                        (
                            "debug_trace_registry",
                            lambda: unregister_debug_trace_logger(session_id),
                        ),
                    )
                )
            if image_files_token is not None:
                from jiuwenswarm.agents.harness.common.multimodal import (
                    reset_current_multimodal_image_files,
                )
                cleanup_steps.append(
                    (
                        "multimodal_images",
                        lambda: reset_current_multimodal_image_files(image_files_token),
                    )
                )
            if emitted_chat_error and perf_summary_status != "cancelled":
                perf_summary_status = "error"
            if perf_context_initialized:
                cleanup_steps.extend(
                    (
                        (
                            "perf_finalize",
                            lambda: finalize_perf_summary_request(
                                request.request_id,
                                status=perf_summary_status,
                            ),
                        ),
                        (
                            "perf_context",
                            lambda: clear_perf_summary_context(
                                getattr(self, "_request_summary_rail", None),
                                session_id=session_id,
                                request_id=request.request_id,
                            ),
                        ),
                    )
                )
            if session_task_registered:
                cleanup_steps.append(
                    ("session_task", lambda: self._unregister_session_agent_task(session_id))
                )
            # Always clean up rail state — process_interrupt's
            # _stop_session_interrupt_work sets abort flags but does NOT
            # call cleanup_session(), so skipping cleanup here would leak
            # _abort_requested / _pause_events entries on long-lived adapters.
            if session_active:
                cleanup_steps.append(
                    (
                        "session_active",
                        lambda: self._unmark_session_active(
                            session_id,
                            cleanup_rail=True,
                        ),
                    )
                )
            if request_env_tokens is not None:
                cleanup_steps.append(
                    (
                        "request_env",
                        lambda: self._reset_request_env_bindings(*request_env_tokens),
                    )
                )
            if token_perm_sid is not None:
                cleanup_steps.append(
                    (
                        "permission_session",
                        lambda: reset_permissions_session_scope(token_perm_sid),
                    )
                )
            if token_perm_agent is not None:
                cleanup_steps.append(
                    (
                        "permission_agent",
                        lambda: reset_permissions_agent_base(token_perm_agent),
                    )
                )
            if token_perm is not None:
                cleanup_steps.append(
                    ("permission", lambda: cleanup_permission_context(token_perm))
                )
            if token_cid is not None:
                cleanup_steps.append(
                    ("permission_channel", lambda: TOOL_PERMISSION_CHANNEL_ID.reset(token_cid))
                )
            cleanup_steps.extend(
                (
                    (
                        "runtime_context",
                        lambda: self._reset_stream_runtime_context(
                            cron_context_tokens,
                            stream_consumer_cancelled=stream_consumer_cancelled,
                        ),
                    ),
                    ("trace_model", lambda: _LLM_TRACE_MODEL_NAME.reset(token_trace_model)),
                    ("trace_iteration", lambda: _LLM_TRACE_ITERATION.reset(token_trace_iter)),
                    ("trace_request", lambda: _LLM_TRACE_REQUEST_ID.reset(token_trace_rid)),
                    ("trace_session", lambda: _LLM_TRACE_SESSION_ID.reset(token_trace_sid)),
                    ("log_session", lambda: reset_log_session_id(token_log_sid)),
                )
            )
            step_error = _run_cleanup_steps(cleanup_steps)
            if cleanup_error is None:
                cleanup_error = step_error
            if initialization_complete:
                try:
                    await self._maybe_apply_pending_reload()
                except BaseException as exc:
                    if cleanup_error is None:
                        cleanup_error = exc
                    logger.warning(
                        "[JiuWenSwarmDeepAdapter] cleanup failed: "
                        "step=pending_reload error_type=%s",
                        type(exc).__name__,
                    )
            # 流式 chat 收尾补 commit：把本轮 context_engine 内存 context 落盘到 checkpointer。
            # 根因：流式路径 session.commit() 挂在 need_cleanup 下，而 adapter 预绑定 session 致
            # need_cleanup=False，commit 被跳过 → 跨重启/跨 channel 下一轮 restore 出来历史为空，
            # agent 从头重新调研。对齐 _persist_cron_checkpoint 显式补一次落盘，覆盖 officeclaw
            # 等非 cron 普通会话。失败不阻断清理（仅记 cleanup_error），对齐周围姿势。
            if initialization_complete:
                try:
                    await self._persist_session_checkpoint(session_id, rid)
                except BaseException as exc:
                    if cleanup_error is None:
                        cleanup_error = exc
                    logger.warning(
                        "[JiuWenSwarmDeepAdapter] cleanup failed: "
                        "step=session_checkpoint error_type=%s",
                        type(exc).__name__,
                    )
                try:
                    self._clear_hitl_awaiting_if_interrupt_gone(session_id)
                except BaseException as exc:
                    if cleanup_error is None:
                        cleanup_error = exc
                    logger.warning(
                        "[JiuWenSwarmDeepAdapter] cleanup failed: "
                        "step=hitl_awaiting_clear error_type=%s",
                        type(exc).__name__,
                    )
            if active_error is None and cleanup_error is not None:
                raise cleanup_error

        summary_chunk = self._log_and_make_usage_summary_chunk(
            request_id=rid,
            channel_id=cid,
            session_id=session_id,
            usage_accumulator=usage_accumulator,
            perf_usage_fallback=perf_usage_fallback,
        )
        if summary_chunk is not None:
            yield summary_chunk

        if hitl_pending_stream:
            # HITL 暂停：以 awaiting_user_input 终结帧收尾，网关出站会把该帧转成
            # is_final=False 的 in_progress 帧，前端流保持开启等待用户作答。
            yield AgentResponseChunk(
                request_id=rid,
                channel_id=cid,
                payload={
                    "event_type": "chat.invocation_paused",
                    "awaiting_user_input": True,
                },
                is_complete=True,
            )
        else:
            # 重放轮正常完成且无新卡在飞：轮次收口（相位回 idle + 全部
            # 活卡转死卡，见方法 docstring）。
            self._mark_round_end_inmemory()
            yield AgentResponseChunk(
                request_id=rid,
                channel_id=cid,
                payload=None,
                is_complete=True,
            )


    @property
    def _ask_user_card_seq(self) -> dict[str, int]:
        # thin delegate：守护直接断言 adapter._ask_user_card_seq 的测试
        return self._outer_call_dedup.card_seq

    @_ask_user_card_seq.setter
    def _ask_user_card_seq(self, value: dict[str, int]) -> None:
        self._outer_call_dedup.card_seq = value

    def _dedupe_ask_user_card(
        self,
        parsed: dict | None,
        emitted_request_ids: set[str],
        emitted_questions: dict[str, str],
    ) -> bool:
        """ask_user 卡片去重与序号区分；返回 True 表示跳过本张卡。

        - 同一中断的多通道重复（独立 ``__interaction__`` 与 controller 嵌套）：
          同 call id + 同 questions → 跳过。
        - 挂起表复用（跨请求）：该 base 仍有同 questions 的活卡挂起（作答
          消费时销毁，见 _consume_hitl_live_card_for_answer）→ 重发原卡
          而非生成新代。典型场景：乱序点击后 resume 重放会重新走到未作答
          interrupt 的发卡点，若无此分支将诞生 ``{id}#{n+1}`` 新卡取代原卡
          ——用户点回原卡即被 stale 守卫拒绝，空流被 relay-claw 空回弹启发式
          误判中止（full.log 2026-09-28 事故形态）。重发同 request_id 对
          relay-claw 五层幂等（注册早退 + 前端 requestId 去重），wire 协议
          零变动；序号计数不动（不新增代次）。
        - 同一外层 skill_acceleration_exec 内的第 N 次中断共用同一 call id：
          questions 不同 → 卡片 request_id 改为 ``{id}#{n}`` 放行（前端才显示为
          独立卡片）；作答回传时由 _build_interactive_input_from_answers 入口
          剥掉后缀对齐 harness 原始 id。序号计数在 adapter 实例上跨请求存续。
        """
        if not isinstance(parsed, dict):
            return False
        if parsed.get("event_type") != "chat.ask_user_question":
            return False
        request_id = str(parsed.get("request_id") or "").strip()
        if not request_id:
            return False
        questions_key = _ask_user_questions_key(parsed)
        if any(
            (fid == request_id or fid.startswith(f"{request_id}#"))
            and qk == questions_key
            for fid, qk in emitted_questions.items()
        ):
            return True
        # 挂起表复用：活卡还挂着且 questions 一致 → 重发原卡（不改代次、
        # 不动相位）；questions 不同则落回下方新代逻辑（合法 re-ask 场景）。
        live_final = getattr(self, "_hitl_base_live_instance", {}).get(request_id)
        live_questions = getattr(self, "_hitl_base_live_questions", {}).get(request_id)
        if live_final and live_questions is not None and live_questions == questions_key:
            parsed["request_id"] = live_final
            emitted_request_ids.add(live_final)
            emitted_questions[live_final] = questions_key
            return False
        final_id = self._outer_call_dedup.next_final_id(request_id)
        emitted_request_ids.add(final_id)
        emitted_questions[final_id] = questions_key
        if final_id != request_id:
            parsed["request_id"] = final_id
        # 中断实例活性登记：新卡发出即取代同 base 的旧卡（旧卡应答将成为
        # stale 被守卫拒绝）。同一中断的多通道重复已在上方 questions_key
        # 判定中跳过，不会走到这里。
        self._register_hitl_card_instance(
            base_id=request_id, final_id=final_id, questions_key=questions_key
        )
        # 中断状态机：新卡片发出 → 相位重开为 paused（取消上一代终态）。
        # 只标内存态（runtime/loop session）：HITL 中断时 checkpointer 的
        # interrupt_agent_execute 会随 loop session 状态落盘；卡片本身是
        # 低频事件，异步磁盘写不在此处（同步方法）展开。
        self._mark_interrupt_paused_inmemory(card_id=final_id, source=str(parsed.get("source") or ""))
        return False

    def _register_hitl_card_instance(
        self,
        *,
        base_id: str,
        final_id: str,
        questions_key: str = "",
    ) -> None:
        """登记新卡片实例并取代同 base 的旧卡（旧卡标记为死卡）。

        questions_key 随活卡一起登记（挂起表复用判定用）；空串表示未知
        questions（外部直接调用兼容路径），永不命中复用分支——落回新代
        逻辑，保守安全。

        死卡集供 guard_stale_interrupt_response 拒绝旧卡应答；被取代的
        旧卡不再向前端广播失效事件——旧卡应答会被守卫拒绝，屏幕上的
        旧卡由新卡到达自行覆盖或随会话清理。
        """
        try:
            self._hitl_card_instances[final_id] = base_id
            prev_live = self._hitl_base_live_instance.get(base_id)
            if prev_live is not None and prev_live != final_id:
                self._hitl_dead_card_ids.add(prev_live)
            self._hitl_base_live_instance[base_id] = final_id
            self._hitl_base_live_questions[base_id] = questions_key
            # 有界注册表：防止长生命周期 adapter 无限增长
            if len(self._hitl_card_instances) > 1024:
                for old_id in list(self._hitl_card_instances.keys())[:512]:
                    old_base = self._hitl_card_instances.pop(old_id, None)
                    self._hitl_dead_card_ids.discard(old_id)
                    # 淘汰条目若恰为该 base 的当前活卡，live/questions 一并
                    # 摘除（否则两表泄漏指向已淘汰 final_id 的悬空条目）。
                    if (
                        old_base is not None
                        and self._hitl_base_live_instance.get(old_base) == old_id
                    ):
                        self._hitl_base_live_instance.pop(old_base, None)
                        self._hitl_base_live_questions.pop(old_base, None)
                if len(self._hitl_dead_card_ids) > 2048:
                    self._hitl_dead_card_ids.clear()
        except Exception:  # noqa: BLE001 — 登记失败不影响发卡主流程
            logger.debug(
                "[JiuWenClaw] register hitl card instance failed base=%s final=%s",
                base_id,
                final_id,
                exc_info=True,
            )

    def _invalidate_all_hitl_card_instances(self) -> None:
        """终态/轮次结束：全部活卡转死卡（注册表未初始化时 no-op）。"""
        live = getattr(self, "_hitl_base_live_instance", None)
        dead = getattr(self, "_hitl_dead_card_ids", None)
        if not isinstance(live, dict) or not isinstance(dead, set):
            return
        for final_id in live.values():
            dead.add(final_id)
        live.clear()
        questions = getattr(self, "_hitl_base_live_questions", None)
        if isinstance(questions, dict):
            questions.clear()

    def _consume_hitl_live_card_for_answer(self, request: AgentRequest) -> None:
        """作答被接受（stale 守卫放行后）：销毁该 base 的挂起表活条目。

        挂起表的语义是"还挂着没有"而非"发过没有"：作答被接受即不再挂起。
        条目销毁后，resume 重放若重新走到同 base 发卡点，说明答案未注入该
        interrupt（或新 questions），按新代兜底而非误判复用。销毁不进死卡
        集——同代卡的重复应答由 PermissionResponseLedger 按原始 id 幂等
        去重（语义锚点 test_stale_answer_rejects_non_live_generation_of_
        known_base：销毁后该卡应答 base 未登记，fail-open）。
        """
        params = request.params if isinstance(getattr(request, "params", None), dict) else {}
        base_id = strip_hitl_seq_suffix(str(params.get("request_id") or ""))
        if not base_id:
            return
        live = getattr(self, "_hitl_base_live_instance", None)
        if isinstance(live, dict):
            live.pop(base_id, None)
        questions = getattr(self, "_hitl_base_live_questions", None)
        if isinstance(questions, dict):
            questions.pop(base_id, None)

    def _is_stale_hitl_card_answer(self, final_id: str) -> bool:
        """应答是否命中已死卡片实例（未登记的卡片 fail-open 由相位守卫裁决）。

        序号后缀正判扩展：未登记的 ``{base}#{n}`` 应答，若其 base 的当前代卡
        登记在案且不是该 id，同样判陈旧——同权限 re-ask 场景下，上层对旧代卡
        的迟到应答与伪造代次不得进入 runtime（BUG20260928373903 复读风暴）；
        当前代卡（同 base 顺序下一个权限门）不受影响（CR-1）。base 未登记仍
        fail-open（重启恢复 / 未走登记发卡路径）。
        """
        if not final_id:
            return False
        dead_ids = getattr(self, "_hitl_dead_card_ids", frozenset())
        if final_id in dead_ids:
            return True
        base_id = getattr(self, "_hitl_card_instances", {}).get(final_id)
        if base_id is None:
            live = getattr(self, "_hitl_base_live_instance", {})
            suffix_base = strip_hitl_seq_suffix(final_id)
            if suffix_base != final_id and suffix_base in live:
                return live.get(suffix_base) != final_id
            return False
        live = getattr(self, "_hitl_base_live_instance", {}).get(base_id)
        return live is not None and live != final_id

    def _mark_interrupt_paused_inmemory(self, *, card_id: str, source: str = "") -> None:
        """新 HITL 卡片发出的内存态相位标记（best-effort，失败不阻断发卡）。"""
        # getattr 防御：__new__ 构造的 adapter（单测）无 _instance 属性时
        # no-op，保持 best-effort 约定（AttributeError 不得逃逸阻断发卡）。
        instance = getattr(self, "_instance", None)
        if instance is None:
            return
        try:
            proxy = build_flag_proxy(
                getattr(instance, "_interaction_session", None),
                getattr(instance, "loop_session", None),
            )
            if proxy.sessions:
                mark_interrupt_paused(proxy, card_id=card_id, source=source)
        except Exception:  # noqa: BLE001 — 相位标记失败不影响发卡主流程
            logger.debug(
                "[JiuWenClaw] mark interrupt paused failed card_id=%s",
                card_id,
                exc_info=True,
            )

    def mark_interrupt_resumed_inmemory(self, *, source: str = "") -> None:
        """Public phase-mark entry for peers (root adapter -> session adapter)."""
        self._mark_interrupt_resumed_inmemory(source=source)

    def _mark_interrupt_resumed_inmemory(self, *, source: str = "") -> None:
        """应答受理并进入重放（RESUME_SIGNAL 到达）：相位 → resumed。

        仅在当前相位为 paused 时转换（幂等：重复 resume 信号 / 其他相位
        no-op），避免把状态机警告变成信号噪音。与 paused 标记同力度：只写
        内存态，跨重启相位恢复由新卡发出的重开语义兜底。
        """
        instance = getattr(self, "_instance", None)
        if instance is None:
            return
        try:
            proxy = build_flag_proxy(
                getattr(instance, "_interaction_session", None),
                getattr(instance, "loop_session", None),
            )
            if not proxy.sessions:
                return
            phase = get_interrupt_phase(proxy)
            if (phase or {}).get("phase") != PHASE_PAUSED:
                return
            mark_interrupt_resumed(proxy, source=source)
        except Exception:  # noqa: BLE001 — 相位标记失败不影响重放主流程
            logger.debug(
                "[JiuWenClaw] mark interrupt resumed failed",
                exc_info=True,
            )

    def _mark_interrupt_idle_inmemory(self) -> None:
        """重放轮次正常完成且无新卡在飞：相位 → idle。

        仅在当前相位为 resumed 时转换——paused（卡在飞等待作答）与终态
        （cancel/supplement 的守卫语义需跨请求存活）均保持原状，普通轮次
        （idle）no-op 避免 idle→idle 噪音。
        """
        instance = getattr(self, "_instance", None)
        if instance is None:
            return
        try:
            proxy = build_flag_proxy(
                getattr(instance, "_interaction_session", None),
                getattr(instance, "loop_session", None),
            )
            if not proxy.sessions:
                return
            phase = get_interrupt_phase(proxy)
            if (phase or {}).get("phase") != PHASE_RESUMED:
                return
            mark_interrupt_idle(proxy)
        except Exception:  # noqa: BLE001 — 相位标记失败不影响轮次收尾
            logger.debug(
                "[JiuWenClaw] mark interrupt idle failed",
                exc_info=True,
            )

    def _mark_round_end_inmemory(self) -> None:
        """轮次正常完成且无新卡在飞：相位回 idle + 全部活卡转死卡。

        idle 标记仅 resumed 时转换（paused/终态/普通轮次 no-op）；活卡
        失效无条件执行——走到本调用点时本轮流内已无 pending 卡（在飞的
        轮次走 paused 收尾分支），注册表残留的活卡必然是历史轮已答/被
        绕开的死卡。失效后其应答由 ``guard_stale_interrupt_response``
        回 ``stale_interrupt_response`` 拒绝，不再 fail-open 静默吞答案
        （兑现注册表注释「轮次结束」失效语义）。
        """
        self._mark_interrupt_idle_inmemory()
        self._invalidate_all_hitl_card_instances()

    async def guard_stale_interrupt_response(self, request: AgentRequest) -> bool:
        """终态守卫：HITL 应答是否落在已被取消/补充的会话上（True = 过期，应拒绝）。

        读取磁盘态（临时 session pre_run）与内存态（runtime session）的中断
        相位；cancelled / supplemented 终态表示上一代中断已死——其卡片应答
        一律拒绝，防止"点一张旧卡 → resume 重放 → 再弹新卡"的反馈循环与
        死卡点击进入 runtime。守卫只读不写，失败时 fail-open（放行）。

        P2 追加：活性卡守卫——应答 request_id 命中活性注册表中的死卡实例
        （同 base 已被新卡取代）时同样拒绝；未登记的卡片 fail-open 交给
        相位守卫裁决。
        """
        params = request.params if isinstance(getattr(request, "params", None), dict) else {}
        answer_card_id = str(params.get("request_id") or "").strip()
        if self._is_stale_hitl_card_answer(answer_card_id):
            logger.info(
                "[JiuWenClaw] stale hitl card answer rejected: "
                "session_id=%s card_id=%s request_id=%s",
                getattr(request, "session_id", ""),
                answer_card_id,
                getattr(request, "request_id", ""),
            )
            return True
        session_id = str(getattr(request, "session_id", "") or "").strip()
        if not session_id or self._instance is None:
            return False
        try:
            from openjiuwen.core.session.agent import create_agent_session
            session = create_agent_session(session_id=session_id, card=self._instance.card)
            await session.pre_run(inputs=None)
            try:
                runtime_session = getattr(self._instance, "_interaction_session", None)
                proxy = build_flag_proxy(session, runtime_session)
                stale = is_interrupt_terminal(proxy)
                if stale:
                    phase = get_interrupt_phase(proxy) or {}
                    logger.info(
                        "[JiuWenClaw] stale interrupt response rejected: "
                        "session_id=%s phase=%s card_id=%s request_id=%s",
                        session_id,
                        phase.get("phase"),
                        phase.get("card_id"),
                        getattr(request, "request_id", ""),
                    )
                return stale
            finally:
                try:
                    await session.post_run()
                except Exception:
                    logger.debug("[JiuWenClaw] guard post_run failed", exc_info=True)
        except Exception:  # noqa: BLE001 — 守卫失败 fail-open
            logger.warning(
                "[JiuWenClaw] guard_stale_interrupt_response failed session_id=%s "
                "(fail-open)",
                session_id,
                exc_info=True,
            )
            return False

    async def _handle_memory_rail_by_config(self, mode: str):
        config = (
            self._startup_config_base
            if isinstance(self._startup_config_base, dict)
            else get_config()
        )
        if get_memory_mode(config) == "local":
            # 引擎门禁：memory.engine 未放行内置时，等同于禁用
            builtin_on = (
                not getattr(self, "_eternal_conversation_enabled", False)
                and is_builtin_memory_allowed(config)
                and is_memory_enabled(mode, config)
            )
            if builtin_on:
                # 开启记忆
                new_embed_fp = _embedding_config_fingerprint(config)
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
            session_id=self._parent_session_id,
            thread_id=self._parent_thread_id,
        )

    async def _handle_external_memory_rail_by_config(self):
        """Register / unregister ExternalMemoryRail based on config.

        External memory is mode-independent — configured once and active in
        the merged agent mode. `_external_memory_rail_registered` dedups
        repeated calls from `_update_agent_rails()`.
        Not part of `_get_current_agent_rails()`, so it is not torn down on
        config hot-reload (preserves prefetch cache + circuit breaker state).
        """
        from jiuwenswarm.agents.harness.common.memory.external_memory_config import (
            is_external_memory_enabled,
        )

        config = get_config()
        if is_external_memory_enabled(config) and not getattr(
            self, "_eternal_conversation_enabled", False
        ):
            if self._external_memory_rail_registered:
                return
            if self._external_memory_rail is None:
                self._external_memory_rail = self._build_external_memory_rail()
            if self._external_memory_rail is None:
                return
            try:
                await self._instance.register_rail(self._external_memory_rail)
                self._external_memory_rail_registered = True
                logger.info("[JiuWenSwarmDeepAdapter] ExternalMemoryRail registered")
            except Exception as exc:
                logger.error("[JiuWenSwarmDeepAdapter] ExternalMemoryRail register failed: %s", exc)
                self._external_memory_rail = None
        elif self._external_memory_rail is not None and self._external_memory_rail_registered:
            # Call on_session_end BEFORE unregister_rail: unregister -> uninit()
            # is sync, and run_coroutine_threadsafe from the same event loop
            # thread would deadlock.
            provider = getattr(self._external_memory_rail, "_provider", None)
            if provider is not None and hasattr(provider, "on_session_end"):
                try:
                    await provider.on_session_end()
                except Exception as exc:
                    logger.debug("[JiuWenSwarmDeepAdapter] on_session_end failed: %s", exc)
            try:
                await self._instance.unregister_rail(self._external_memory_rail)
                logger.info("[JiuWenSwarmDeepAdapter] ExternalMemoryRail unregistered")
            except Exception as exc:
                logger.warning(
                    "[JiuWenSwarmDeepAdapter] ExternalMemoryRail unregister failed: %s", exc
                )
            self._external_memory_rail = None
            self._external_memory_rail_registered = False

    @staticmethod
    def _build_office_ace_user_profile_rail():
        """Build OfficeAceUserProfileRail from config, or None if disabled/failed.

        启用条件由 external memory 开关 + provider=officeace_cloud + 凭证齐全隐含控制
        （``get_office_ace_user_profile_config`` 综合判定，``cfg["enabled"]`` 为结果）。
        不满足 → 返回 None（rail 不挂载，零残留）。
        """
        from jiuwenswarm.agents.harness.common.memory.external_memory_config import (
            get_office_ace_user_profile_config,
        )
        from jiuwenswarm.agents.harness.common.rails.office_ace_user_profile import (
            OfficeAceUserProfileRail,
            UserProfileConfig,
        )

        cfg = get_office_ace_user_profile_config(get_config())
        if not cfg["enabled"]:
            logger.info(
                "[JiuWenSwarmDeepAdapter] OfficeAceUserProfileRail disabled "
                "(external memory off / provider not officeace_cloud / credentials incomplete)",
            )
            return None
        try:
            rail = OfficeAceUserProfileRail(UserProfileConfig(**cfg))
            logger.info(
                "[JiuWenSwarmDeepAdapter] OfficeAceUserProfileRail create success "
                "(user=%s, endpoint=%s)",
                cfg["user_id"],
                cfg["endpoint"],
            )
            return rail
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "[JiuWenSwarmDeepAdapter] OfficeAceUserProfileRail create failed: %s",
                exc,
            )
            return None

    async def _handle_office_ace_user_profile_rail_by_config(self):
        """Register / unregister OfficeAceUserProfileRail based on config.

        Mode-independent（同 ExternalMemoryRail），不随 config 热重载销毁。
        画像按需拉取：rail 的 before_model_call 在本地缓存失效时才 fetch
        （per-agent user_id）。
        """
        from jiuwenswarm.agents.harness.common.memory.external_memory_config import (
            is_office_ace_user_profile_enabled,
        )

        config = get_config()
        if is_office_ace_user_profile_enabled(config):
            if self._office_ace_user_profile_rail_registered:
                return
            if self._office_ace_user_profile_rail is None:
                self._office_ace_user_profile_rail = (
                    self._build_office_ace_user_profile_rail()
                )
            if self._office_ace_user_profile_rail is None:
                return
            try:
                await self._instance.register_rail(self._office_ace_user_profile_rail)
                self._office_ace_user_profile_rail_registered = True
                logger.info(
                    "[JiuWenSwarmDeepAdapter] OfficeAceUserProfileRail registered",
                )
            except Exception as exc:
                logger.error(
                    "[JiuWenSwarmDeepAdapter] OfficeAceUserProfileRail register failed: %s",
                    exc,
                )
                self._office_ace_user_profile_rail = None
        elif (
            self._office_ace_user_profile_rail is not None
            and self._office_ace_user_profile_rail_registered
        ):
            try:
                await self._instance.unregister_rail(
                    self._office_ace_user_profile_rail,
                )
                self._office_ace_user_profile_rail_registered = False
                logger.info(
                    "[JiuWenSwarmDeepAdapter] OfficeAceUserProfileRail unregistered",
                )
            except Exception as exc:
                logger.warning(
                    "[JiuWenSwarmDeepAdapter] OfficeAceUserProfileRail unregister failed: %s",
                    exc,
                )
            self._office_ace_user_profile_rail = None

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

    async def generate_recap(
        self,
        session_id: str,
        request: AgentRequest | None = None,
    ) -> dict[str, Any]:
        """生成会话快速回顾（read-only，不修改对话历史）。

        取最近30条消息 → fast model → 1-3句摘要。
        """
        if not self._is_session_scoped_adapter:
            session_adapter = await self._get_or_create_session_adapter(
                session_id,
                request=request,
            )
            try:
                return await session_adapter.generate_recap(
                    session_id=session_id,
                    request=request,
                )
            finally:
                await self._evict_idle_session_adapters()

        from jiuwenswarm.server.runtime.agent_adapter.recap_prompts import (
            RECENT_MESSAGE_WINDOW,
            build_recap_prompt,
        )

        messages = self._get_recent_messages(session_id, window=RECENT_MESSAGE_WINDOW)
        if inspect.isawaitable(messages):
            messages = await messages
        if not messages:
            return {"status": "no_turn"}

        # 透传主 agent tools schema 保 cache key（工具执行由单轮 + tool_use 丢弃禁止）
        tools = await self._get_agent_tools(session_id)

        prompt = build_recap_prompt(memory=None, language=self._resolve_prompt_language())
        summary_text = await self._call_model_for_recap(messages, prompt, tools=tools or None)
        if not summary_text:
            return {"status": "failed", "error": "Model returned empty response"}

        return {"status": "ok", "summary": summary_text.strip()}

    @staticmethod
    def _filter_recapworthy_history_records(records: list[Any]) -> list[Any]:
        """Filter disk history records into recap/btw-worthy messages."""
        from types import SimpleNamespace

        if not records:
            return []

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
        return recapworthy

    async def _get_recent_messages(self, session_id: str, window: int = 30) -> list[Any]:
        """从当前 agent 对话上下文中提取最近N条消息。

        查找顺序：
        1. 当前 adapter 的 context_engine（session-scoped adapter 自身或已加载的 parent）
        2. 父 adapter 查找 session-scoped child adapter 的 context_engine
           （解决 /btw 等侧查询在 parent adapter 上执行时，会话上下文在 child adapter
           中而 parent 的 context_engine 未加载该 session 的问题）
        3. 回退到从磁盘读取兼容格式的 history 文件（``asyncio.to_thread``）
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

        # --- 回退路径：从磁盘读取兼容格式 history（off event loop）---
        # 典型场景：/resume 之后，context_engine 还未加载新 session 的上下文，
        # 但磁盘上已有该 session 的历史消息。
        try:
            records = await asyncio.to_thread(load_history_records, session_id)
            if not records:
                logger.debug(
                    "[JiuWenSwarmDeepAdapter] _get_recent_messages: no history records on disk for session %s",
                    session_id,
                )
                return []

            recapworthy = self._filter_recapworthy_history_records(records)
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
            result = await self._model.invoke(recap_messages, tools=tools, request_purpose="recap")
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
        if inspect.isawaitable(messages):
            messages = await messages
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
            logger.warning(
                "[JiuWenSwarmDeepAdapter] repair skipped: no model instance available "
                "(cache_keys=%s default=%s)",
                list(self._model_cache)[:5], self._default_model_name or "<unset>",
            )
            return None
        from openjiuwen.core.foundation.llm.schema.message import UserMessage

        result = await self._model.invoke(
            [UserMessage(content=prompt)],
            temperature=0,
            request_purpose="repair",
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

        recap_messages = _build_messages_for_model(messages_to_summarize)
        if not recap_messages:
            return {"status": "no_turn"}

        # Add the prompt as the final user message
        from openjiuwen.core.foundation.llm.schema.message import UserMessage
        recap_messages.append(UserMessage(content=prompt))

        try:
            result = await self._model.invoke(recap_messages, temperature=0, request_purpose="summary")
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

        async def _cleanup_evolution_rail(*, cancel: bool = False) -> None:
            if self._skill_evolution_rail is None:
                return
            try:
                rail = self._skill_evolution_rail
                if cancel:
                    cancel_fn = getattr(rail, "cancel_pending_evolution", None)
                    if cancel_fn is not None:
                        await cancel_fn()
                        return
                await rail.cleanup_background_tasks()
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

            active = False
            last_event_at = time.monotonic()
            event_timeout_sec = resolve_evolution_event_timeout_sec(
                self._skill_evolution_rail,
                fallback_sec=TEAM_EVOLUTION_EVENT_TIMEOUT_SEC,
            )

            while True:
                if self._skill_evolution_rail is None:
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
                        # Drain any queued auto rebuilds before abandoning the watcher.
                        self._schedule_pending_auto_rebuild(rid)
                        await _cleanup_evolution_rail(cancel=True)
                        return
                    await asyncio.sleep(TEAM_EVOLUTION_IDLE_SLEEP_SEC)
                    continue
                last_event_at = time.monotonic()

                # Queue + schedule on persist (``auto_approved``) immediately.
                # Direct-LLM rebuild does not share DeepAgent, so do not wait for
                # watcher terminal. Do not treat ``completed`` as persist: SDK may
                # emit stage=completed with skill_name for ``no_evolution_no_records``,
                # and team rail emits completed when a request is merely ready.
                # Per-skill gate: only selfEvolution=auto is queued inside
                # ``_queue_auto_rebuild_skill``. Terminal paths still schedule as a
                # no-op-safe safety net when pending is empty.
                for evt in events:
                    payload = event_payload_dict(evt)
                    meta = evolution_meta_from_payload(payload) or {}
                    skill_name = str(
                        payload.get("skill_name")
                        or meta.get("skill_name")
                        or ""
                    ).strip()
                    raw_stage = str(
                        payload.get("stage") or meta.get("stage") or ""
                    ).strip().lower()
                    if skill_name and raw_stage == "auto_approved":
                        try:
                            store = self._get_disk_evolution_store()
                            subject = evolution_version_ctl.resolve_subject(store, skill_name)
                            items = await snapshot_auto_evolution_metric_items(
                                store,
                                skill_name,
                                subject_kind=str(subject.get("kind") or "skill") or None,
                                request_id=rid,
                            )
                            new_items = self._filter_unreported_generated_items(
                                skill_name, items
                            )
                            if not new_items:
                                logger.warning(
                                    "[JiuWenSwarmDeepAdapter] skip generated metrics: "
                                    "request_id=%s skill=%s reason=no_new_items "
                                    "snapshot_count=%s",
                                    rid,
                                    skill_name,
                                    len(items),
                                )
                            else:
                                await push_evolution_generated(
                                    push_context,
                                    request_id=rid,
                                    skill_name=skill_name,
                                    items=new_items,
                                    build_push_message=build_server_push_message,
                                    source="auto",
                                )
                        except Exception as exc:
                            logger.warning(
                                "[JiuWenSwarmDeepAdapter] auto generated metrics "
                                "push failed: request_id=%s skill=%s error=%s",
                                rid,
                                skill_name,
                                exc,
                            )
                        self._queue_auto_rebuild_skill(
                            skill_name,
                            source=AUTO_REBUILD_SOURCE_WATCHER,
                            session_id=session_id,
                            channel_id=cid,
                            request_id=rid,
                            push_metrics=True,
                        )
                        self._schedule_pending_auto_rebuild(rid)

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
                    parse_stream_chunk=_parse_stream_chunk,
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
                        self._schedule_pending_auto_rebuild(rid)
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
                    # Safety net: primary schedule is on auto_approved (direct LLM).
                    self._schedule_pending_auto_rebuild(rid)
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
                        self._schedule_pending_auto_rebuild(rid)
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
                    # Safety net: primary schedule is on auto_approved (direct LLM).
                    self._schedule_pending_auto_rebuild(rid)
                    return
        except asyncio.CancelledError:
            try:
                current_task = asyncio.current_task()
                graceful = bool(
                    getattr(current_task, "_evolution_watcher_graceful", False)
                )
                await _cleanup_evolution_rail(cancel=not graceful)
            finally:
                raise
        except Exception as exc:
            logger.warning("[JiuWenSwarmDeepAdapter] evolution watcher failed: %s", exc)
            try:
                await _push_status("end", "hidden", "")
            except Exception:
                pass

    async def _cleanup_ttse_background_tasks(self, rid: str, session_id: str) -> None:
        """Wait for TTSE background induction without draining approval events."""
        rail = self._ttse_rail
        if rail is None:
            return
        try:
            cleanup = getattr(rail, "cleanup_background_tasks", None)
            if cleanup is not None:
                await cleanup()
        except Exception as exc:
            logger.warning(
                "[JiuWenSwarmDeepAdapter] TTSE cleanup failed: request_id=%s "
                "session_id=%s error=%s",
                rid,
                session_id,
                exc,
            )

    def _on_evolution_watcher_done(self, task: asyncio.Task) -> None:
        """Callback when an evolution watcher task completes.

        Discards the task from the tracking set and logs any exception.
        """
        watchers = getattr(self, "_evolution_watchers", None)
        if isinstance(watchers, dict):
            for key, current_task in list(watchers.items()):
                if current_task is task:
                    watchers.pop(key, None)
        watcher_tasks = getattr(self, "_evolution_watcher_tasks", None)
        if isinstance(watcher_tasks, set):
            watcher_tasks.discard(task)
        try:
            task.result()
        except asyncio.CancelledError:
            # Supersession and adapter teardown intentionally cancel old watchers.
            return
        except Exception as exc:
            logger.warning("[JiuWenSwarmDeepAdapter] evolution watcher task exception: %s", exc)

    def _on_ttse_cleanup_done(self, task: asyncio.Task) -> None:
        """Drop a finished TTSE cleanup task and log a normal failure."""
        self._ttse_cleanup_tasks.discard(task)
        try:
            task.result()
        except Exception as exc:
            logger.warning("[JiuWenSwarmDeepAdapter] TTSE cleanup task exception: %s", exc)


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

    async def _load_rsi_active_harness(self):
        self._rsi_session_harness_id = ""
        self._rsi_harness_install_id = None
        self._rsi_harness_config_path = None
        self._rsi_harness_load_record = None
        if not (get_user_workspace_dir() / "rsi" / "tasks" / "activation.json").is_file():
            return
        from jiuwenswarm.agents.harness.common.rsi.harness_activation import RsiHarnessActivationStore
        from jiuwenswarm.agents.harness.common.rsi.context import get_rsi_workspace_root
        try:
            active = RsiHarnessActivationStore(get_rsi_workspace_root() / "tasks").get_active()
            if active:
                await self.apply_rsi_harness_install("activate", config_path=active["runtime_path"],
                                                     installation_id=active["installation_id"])
        except Exception:
            logger.exception("Failed to restore the active RSI Harness; native agent remains available")

    async def apply_rsi_harness_install(self, operation, *, config_path, installation_id):
        """Apply a new default only to adapters following the global selection."""
        async with self._rsi_harness_lock:
            if getattr(self, "_rsi_session_harness_id", ""):
                return {"status": "SKIPPED", "resources": []}
            return await self._replace_rsi_harness(operation, config_path=config_path, installation_id=installation_id)

    async def _sync_rsi_session_harness(self, request):
        """Restore or change the installed Harness selected for this chat."""
        # 关闭时不访问请求/适配器状态，也不导入可选 Harness 实现。
        if ((get_config() or {}).get("rsi") or {}).get("enabled") is not True:
            return
        if not self._is_session_scoped_adapter or not request.session_id:
            return
        if request.req_method != ReqMethod.CHAT_SEND:
            return
        from jiuwenswarm.server.runtime.session.session_metadata import get_session_metadata, update_session_metadata
        from jiuwenswarm.server.runtime.tenant_agent_pool import TenantAgentPool
        from jiuwenswarm.agents.harness.common.rsi.harness_activation import RsiHarnessActivationStore
        from jiuwenswarm.agents.harness.common.rsi.context import get_rsi_workspace_root

        params = request.params or {}
        mode = str(params.get("mode", "agent")).partition(".")[0]
        if params.get("answers") or params.get("input_mode") == "steer" or mode != "agent":
            return
        field_name = "rsi_harness_installation_id"
        changed = field_name in params
        agent_id, service_id, workspace_key = TenantAgentPool.extract_ids(request)
        root = resolve_tenant_sessions_dir(workspace_key, service_id=service_id, agent_id=agent_id)
        async with self._rsi_harness_lock:
            saved = get_session_metadata(
                request.session_id, enable_writeback=False, sessions_root=root,
            ).get(field_name, "")
            desired = params[field_name] if changed else saved
            if not isinstance(desired, str):
                raise ValueError("RSI Harness 版本必须是字符串，空字符串表示恢复默认")
            current = getattr(self, "_rsi_session_harness_id", "")
            if not desired or desired != current:
                store = RsiHarnessActivationStore(get_rsi_workspace_root() / "tasks")
                selected = store.get_version(desired) if desired else store.get_active()
                if desired and selected is None:
                    raise ValueError("所选 RSI Harness 版本已不可用")
                runtime = (
                    store.validate_runtime_path(selected.get("runtime_path"), require_exists=True)
                    if selected else None
                )
                if desired and runtime is None:
                    raise ValueError("所选 RSI Harness 版本文件不存在")
                installation_id = selected["installation_id"] if runtime else ""
                loaded = getattr(self, "_rsi_harness_install_id", None) or ""
                if installation_id != loaded:
                    await self._replace_rsi_harness(
                        "activate" if runtime else "deactivate",
                        config_path=str(runtime) if runtime else "",
                        installation_id=installation_id,
                    )
                self._rsi_session_harness_id = desired
            if changed and desired != saved:
                update_session_metadata(
                    session_id=request.session_id, sessions_root=root,
                    rsi_harness_installation_id=desired, touch_last_message_at=False, sync_write=True,
                )

    async def _replace_rsi_harness(self, operation, *, config_path, installation_id):
        from openjiuwen.rsi.harness_rsi.package_compat import load_plugin_package
        from jiuwenswarm.agents.harness.common.rsi.errors import RsiHarnessInstallConflict
        instance = getattr(self, "_instance", None)
        if instance is None:
            return {"status": "SKIPPED", "resources": []}
        current = getattr(self, "_rsi_harness_install_id", None)
        if operation == "activate" and current == installation_id:
            return {"status": "ACTIVE", "already_active": True, "resources": []}
        previous = getattr(self, "_rsi_harness_config_path", None)
        record = getattr(self, "_rsi_harness_load_record", None)
        if operation not in {"activate", "deactivate"}:
            raise ValueError("Unsupported RSI operation")
        # Parse and validate before removing the currently active resources.
        spec = load_plugin_package(config_path) if operation == "activate" else None
        if record is not None:
            await instance.unload_extension(record)
        self._rsi_harness_load_record = None
        self._rsi_harness_install_id = None
        self._rsi_harness_config_path = None
        if spec is None:
            return {"status": "INACTIVE", "resources": []}
        try:
            record = await instance.load_plugin_spec(spec)
        except Exception as exc:
            if previous:
                try:
                    self._rsi_harness_load_record = await instance.load_plugin_spec(load_plugin_package(previous))
                    self._rsi_harness_install_id = current
                    self._rsi_harness_config_path = previous
                except Exception as restore:
                    raise RsiHarnessInstallConflict("Harness load and restoration failed") from restore
            raise exc
        self._rsi_harness_load_record = record
        self._rsi_harness_install_id = installation_id
        self._rsi_harness_config_path = config_path
        return {"status": "ACTIVE", "resources": record.refs}



