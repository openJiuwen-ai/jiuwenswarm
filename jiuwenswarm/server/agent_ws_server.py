# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""AgentWebSocketServer - Gateway 与 AgentServer 之间的 WebSocket 服务端."""

from __future__ import annotations

import asyncio
import datetime as _dt
import inspect
import json
import logging
import os
import shutil
import sys
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from threading import Event as ThreadEvent
from typing import Any, ClassVar, NamedTuple, Optional
from weakref import WeakValueDictionary

from openjiuwen.core.common.logging import server_logger
from websockets.exceptions import ConnectionClosed as WebSocketConnectionClosed
from agent_gateway.common.mode_matrix import (
    deprecate_mode,
    is_plan_mode,
    is_single_agent_mode,
    is_team_mode,
)
from agent_gateway.common.interrupt_resume import CLIENT_TOOL_INTERRUPT_SOURCE
from agent_gateway.common.security.ws_origin import (
    extract_handshake_request,
    forbidden_origin_response,
    get_header_value,
    is_allowed_browser_origin,
    is_origin_check_enabled,
)
from agent_gateway.common.session_message import (
    SESSION_MESSAGE_ANONYMOUS_OWNER_METADATA_KEY,
    SESSION_MESSAGE_INTERNAL_KEY,
    SESSION_MESSAGE_ORIGIN,
    SESSION_MESSAGE_OWNER_SCOPE_METADATA_KEY,
)
from agent_gateway.common.ws_diagnostics import (
    describe_ws_exception,
    describe_ws_peer,
    format_ws_diagnostics,
)
from agent_gateway.common.ws_limits import AGENT_WS_MAX_MESSAGE_BYTES
from e2a.constants import (
    E2A_CANCEL_SOURCE_CLIENT_DISCONNECT,
    E2A_INTERNAL_CANCEL_SOURCE_KEY,
    E2A_WIRE_INTERNAL_METADATA_KEYS,
)
from e2a.models import E2AEnvelope
from e2a.wire_codec import (
    encode_agent_chunk_for_wire,
    encode_agent_response_for_wire,
    encode_json_parse_error_wire,
)
from e2a.gateway_normalize import (
    E2A_FALLBACK_FAILED_KEY,
    E2A_INTERNAL_CONTEXT_KEY,
    E2A_LEGACY_AGENT_REQUEST_KEY,
)

from jiuwenswarm.agents.harness.code.prompt.plan_approval import (
    PLAN_MODE_EXITED_EVENT_TYPE,
)
from jiuwenswarm.agents.harness.code.rails.heartbeat.runtime import HeartbeatRailRuntime
from jiuwenswarm.agents.harness.common.a4p.rpc import get_a4p_req_methods
from jiuwenswarm.agents.harness.common.auto_harness import reset_harness_packages_state
from jiuwenswarm.agents.harness.common.plugins.rail_manager import get_rail_manager
from jiuwenswarm.agents.harness.common.rails.permissions.permissions_config_rpc import (
    get_permissions_config_req_methods,
)
from jiuwenswarm.agents.harness.common.rails.permissions.permissions_persist import (
    persist_cli_trusted_directory,
)
from jiuwenswarm.agents.harness.common.tools.acp_output_tools import (
    get_acp_output_manager,
)
from jiuwenswarm.common.config import (
    DEFAULT_SANDBOX_POLICY_FILE,
    DEFAULT_SANDBOX_STARTUP_MODE,
    get_available_models,
    get_config,
    get_config_yaml_mcp_servers,
    get_default_models,
    get_mcp_server_config,
    get_mcp_servers,
    get_sandbox_endpoint,
    get_sandbox_runtime,
    get_sandbox_startup_mode,
    get_sandbox_startup_mode_explicit,
    remove_mcp_server,
    remove_subagent_from_config,
    resolve_preserve_file_sharing_mode_default,
    resolve_sandbox_api_token,
    resolve_sandbox_policy_path,
    set_mcp_server_enabled,
    sync_sandbox_api_token_environ,
    update_sandbox_endpoint,
    update_sandbox_runtime,
    upsert_mcp_server,
    upsert_subagent_in_config,
)
from jiuwenswarm.common.e2a.agent_compat import e2a_to_agent_request
from jiuwenswarm.common.eval_mode import is_single_use_evaluation
from jiuwenswarm.common.request_ext import lift_from_metadata, reset_ext
from jiuwenswarm.common.hooks_config import load_hooks_config
from jiuwenswarm.common.sqlite_config import workspace_sqlite_journal_mode
from jiuwenswarm.common.log_preview import preview_text
from jiuwenswarm.common.model_config_validation import is_placeholder_api_base
from jiuwenswarm.common.schema.agent import (
    AgentRequest,
    AgentResponse,
    AgentResponseChunk,
)
from jiuwenswarm.common.schema.message import ReqMethod
from jiuwenswarm.common.todo_snapshot import load_todo_snapshot_for_frontend
from jiuwenswarm.common.utils import (
    get_agent_root_dir,
    get_agent_sessions_dir,
    get_config_file,
    get_user_workspace_dir,
    mask_sensitive,
)
from jiuwenswarm.common.version import get_runtime_version
from jiuwenswarm.runtime import AgentRuntime
from jiuwenswarm.runtime.service import is_stateless_method_request
from jiuwenswarm.runtime.events import TERMINAL_ERROR_EVENT_TYPES, RuntimeEvent
from jiuwenswarm.runtime.host_services import (
    install_runtime_push_handler,
    restore_runtime_push_handler,
)
from jiuwenswarm.runtime.plan import PlanModeController
from jiuwenswarm.runtime.session.model import AnswerInFlightError, NoControlTargetError
from jiuwenswarm.runtime.client_tools import ClientToolAnswerMismatch
from jiuwenswarm.runtime.interaction import USER_INTERACTION_EVENTS, expired_permission_card_payload
from jiuwenswarm.server.client_attachments import (
    CLIENT_ATTACH_REQ_METHODS,
    close_client_attachments,
    handle_client_attach_request,
    set_conversation_access,
    start_client_attachment_sweep,
)
from jiuwenswarm.runtime.request import (
    PREVIOUS_SESSION_MODE_KEY as _SESSION_PREVIOUS_MODE_KEY,  # noqa: F401
)
from jiuwenswarm.runtime.request import (
    apply_resolved_mode_to_request as _apply_resolved_mode_to_request,
)
from jiuwenswarm.runtime.request import (
    prepare_chat_turn,
    resolve_agent_request_mode,
    resolve_request_project_dir,
    resolve_request_runtime_mode,
)
from jiuwenswarm.runtime.request import (
    sync_chat_request_metadata as _sync_chat_request_metadata,
)
from jiuwenswarm.runtime.session_provisioner import (
    SessionCreateInput,
    SessionForkInput,
    SessionProvisionCommitContext,
    SessionProvisionCommitTiming,
    SessionProvisionError,
    SessionProvisionState,
    SessionSwitchInput,
)
from jiuwenswarm.server.gateway_push.wire import build_server_push_wire
from jiuwenswarm.server.heartbeat_push import (
    merge_heartbeat_push_metadata,
    should_skip_heartbeat_push,
)
from jiuwenswarm.server.middleware.chat import (
    should_trigger_before_chat_request,
    trigger_before_chat_request,
)
from jiuwenswarm.server.personal_context import PersonalContextHostAPI
from jiuwenswarm.server.personal_context.ws_handler import (
    PERSONAL_CONTEXT_REQUEST_METHODS as _PERSONAL_CONTEXT_REQ_METHODS,
    handle_personal_context_request,
)
from jiuwenswarm.server.jiuwenmate.web_adapter import JiuwenMateWebAdapter
from jiuwenswarm.server.app_services import AppServices
from jiuwenswarm.server.runtime.tokenizer_service import TokenizerService
from jiuwenswarm.server.utils.stream_utils import build_manual_compact_state
from jiuwenswarm.server.runtime.session.session_metadata import (
    build_server_push_message,
    get_all_sessions_metadata,
    get_session_metadata,
)
from jiuwenswarm.server.runtime.session.session_message_service import (
    SessionMessageExecutionResult,
    SessionMessageService,
    SessionMessagingError,
)
from jiuwenswarm.server.runtime.session.session_message_store import (
    SessionMessageRecord,
    SessionMessageStore,
)
from jiuwenswarm.server.runtime.session.history_replay import HistoryReplayError
from jiuwenswarm.server.runtime.session.session_history import (
    HistorySnapshotChanged,
    InvalidHistoryCursor,
    append_compact_history_records,
    append_history_record,
    enqueue_history_request_completion,
    is_valid_session_id,
    list_session_subagent_ids,
    read_history_cursor_page,
    read_member_history_records,
    read_team_history_records,
    wait_for_history_receipt,
)
from jiuwenswarm.server.runtime.agent_adapter.sysop_builder import (
    build_adx_sandbox_status_view,
    build_filesystem_policy,
    effective_files_from_policy,
    find_auto_managed_match,
    find_nested_files_conflict,
    list_effective_sandbox_files,
    validate_sandbox_files_runtime,
)
from jiuwenswarm.server.runtime.agent_manager import (
    ACP_DEFAULT_CAPABILITIES,
    AgentManager,
)
from jiuwenswarm.server.runtime.gateway_adapter import (
    AdapterRegistry,
    ConfigAdapter,
    MultimodalConfigAdapter,
    DesignerAdapter,
    HarmonyOSAdapter,
    MemoryAdapter,
    ProjectAdapter,
    SessionAdapter,
    WorkspaceFileAdapter,
)
from jiuwenswarm.server.runtime.gateway_adapter.config_adapter import (
    reload_runtime_after_config_save,
)
from jiuwenswarm.extensions_v2.webui.adapter import WebUIDispatchAdapter
from jiuwenswarm.extensions_v2.management.adapter import PackageManagementAdapter
from jiuwenswarm.server.runtime.session.history_io import run_history_io
from jiuwenswarm.server.runtime.session.workspace_files import SessionWorkspaceFiles
from jiuwenswarm.server.runtime.video_task.server_adapter import VoiceTaskServerAdapter
from jiuwenswarm.server.sandbox.jiuwenbox_runner import JiuwenBoxRunner
from jiuwenswarm.server.utils.utils import is_team_params
from jiuwenswarm.server.wire_truncate import (  # noqa: F401  — re-exported for tests / handlers
    _HISTORY_PAGE_SIZE,
    _HISTORY_RESTORABLE_ASSISTANT_EVENT_TYPES,
    history_assistant_event_is_restorable,
    _HISTORY_WIRE_DEPTH_LIMIT,
    _HISTORY_WIRE_LIST_LIMIT,
    _HISTORY_WIRE_METADATA_STRING_LIMIT,
    _HISTORY_WIRE_RECORD_MAX_BYTES,
    _HISTORY_WIRE_STRING_LIMIT,
    _SPLITTABLE_AGENT_FIELDS,
    _TEAM_HISTORY_DEFAULT_LIMIT,
    _TEAM_HISTORY_DEFAULT_MAX_BYTES,
    _TEAM_HISTORY_FRAME_OVERHEAD_BYTES,
    _TEAM_HISTORY_MAX_LIMIT,
    _TEAM_HISTORY_MAX_MAX_BYTES,
    _TEAM_HISTORY_MIN_MAX_BYTES,
    _WORKFLOW_AGENT_DEFAULT_LIMIT,
    _WORKFLOW_AGENT_FIELD_PART_BYTES,
    _WORKFLOW_AGENT_MAX_LIMIT,
    _WORKFLOW_LIST_DEFAULT_LIMIT,
    _WORKFLOW_LIST_MAX_LIMIT,
    _WORKFLOW_PHASE_DEFAULT_LIMIT,
    _WORKFLOW_PHASE_MAX_LIMIT,
    _build_agent_detail,
    _build_phase_detail_paginated,
    _build_workflow_detail_paginated,
    _build_workflow_list_payload,
    _coerce_int,
    _collapse_oversized_history_record,
    _compact_wire_metadata_value,
    _find_agent,
    _find_phase,
    _json_wire_size,
    _minimal_history_record_for_wire,
    _sanitize_history_record_for_wire,
    _sanitize_history_wire_value,
    _select_history_record_page,
    _split_oversized_agent_fields,
    _truncate_string_by_bytes,
    _workflow_list_summary_item,
    _workflow_phase_summary,
    _workflow_run_meta,
    split_history_record_for_stream,
)
from jiuwenswarm.server.interrupt_intent import (
    normalized_intent_request,
    reject_interrupt_result_payload,
    unknown_interrupt_intent_error,
)
from jiuwenswarm.server.ws_send import send_wire_payload

logger = logging.getLogger(__name__)

_MANUAL_COMPACT_PROCESSOR_TYPES = [
    "MessageSummaryOffloader",
    "RoundLevelCompressor",
]


async def _reuse_server_runtime_dependencies() -> None:
    """Compatibility runtime wrappers borrow dependencies owned by AgentServer."""

# These handlers also perform AgentServer process-lifecycle cleanup that the
# neutral adapters deliberately do not own.  Keep their established branches.
_GATEWAY_ADAPTER_LEGACY_METHODS = frozenset({
    ReqMethod.SESSION_DELETE,
    ReqMethod.SESSION_RENAME,
})


def _parse_single_byte_range(
    range_header: str, file_size: int
) -> tuple[int, int] | None:
    """Parse a single HTTP byte range for file-download bridge handlers."""
    if file_size <= 0:
        return None
    if not range_header.startswith("bytes="):
        return None
    if "," in range_header:
        return None
    start_text, end_text = range_header[6:].split("-", 1) if "-" in range_header[6:] else ("", "")
    if not start_text:
        if not end_text.isdecimal() or int(end_text) <= 0:
            return None
        return max(0, file_size - int(end_text)), file_size - 1
    if not start_text.isdecimal() or (end_text and not end_text.isdecimal()):
        return None
    start = int(start_text)
    if start >= file_size:
        return None
    end = min(int(end_text), file_size - 1) if end_text else file_size - 1
    return (start, end) if end >= start else None

# Session owner preparation completes before the response. Optional KVC signals
# run after the response so affinity latency cannot fail a UI session change.
_background_session_kvc_tasks: set[asyncio.Task] = set()


def _strip_untrusted_session_message_context(request: AgentRequest) -> None:
    """Remove the private origin marker from every Gateway-supplied request."""

    request.trusted_session_message_route = None
    if isinstance(request.params, dict):
        params = dict(request.params)
        params.pop(SESSION_MESSAGE_INTERNAL_KEY, None)
        if isinstance(params.get("metadata"), dict):
            nested_metadata = dict(params["metadata"])
            nested_metadata.pop(SESSION_MESSAGE_INTERNAL_KEY, None)
            params["metadata"] = nested_metadata
        request.params = params
    if isinstance(request.metadata, dict):
        metadata = dict(request.metadata)
        metadata.pop(SESSION_MESSAGE_INTERNAL_KEY, None)
        request.metadata = metadata


def create_auto_harness_service(*args: Any, **kwargs: Any) -> Any:
    """Construct the optional service at its first RPC, outside startup."""
    from jiuwenswarm.agents.harness.common.auto_harness import (
        AutoHarnessService as Service,
    )
    return Service(*args, **kwargs)


def _is_session_prewarm_model_eligible(
    params: dict[str, Any],
    config: dict[str, Any] | None = None,
) -> bool:
    """Return whether session prewarm can safely use the configured default model.

    A prewarmed single-agent child freezes its skill-retrieval budget before the
    first chat request arrives.  Requests for a non-default model must therefore
    create that child on the first chat, when the selected model is available.
    """
    requested = str(params.get("model_name") or "").strip()
    if not requested:
        return True

    resolved_config = config if config is not None else get_config()
    from jiuwenswarm.agents.harness.common.tools.skill_retrieval_toolkits import (
        is_skill_retrieval_enabled,
    )

    # The global switch promises the unchanged legacy runtime when disabled.
    if not is_skill_retrieval_enabled(resolved_config):
        return True

    entries = get_default_models(resolved_config)
    first_identifiers: set[str] | None = None
    selected_identifiers: set[str] | None = None
    name_counts: dict[str, int] = {}
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        model_client_config = entry.get("model_client_config")
        if not isinstance(model_client_config, dict):
            continue
        model_name = str(model_client_config.get("model_name") or "").strip()
        if not model_name:
            continue

        occurrence = name_counts.get(model_name, 0)
        name_counts[model_name] = occurrence + 1
        identifiers = {model_name, f"{model_name}#{occurrence}"}
        alias = str(entry.get("alias") or "").strip()
        if alias:
            identifiers.add(alias)
        if first_identifiers is None:
            first_identifiers = identifiers
        if selected_identifiers is None and entry.get("is_default") is True:
            selected_identifiers = identifiers

    default_identifiers = selected_identifiers or first_identifiers or set()
    return requested in default_identifiers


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

_TRAJECTORY_REQ_METHODS = frozenset(
    {
        ReqMethod.TRAJECTORY_SUBJECTS_LIST,
        ReqMethod.TRAJECTORY_STREAM_FRAMES_GET,
        ReqMethod.TRAJECTORY_SEQUENCES_GET,
        ReqMethod.TRAJECTORY_CHECKPOINTS_GET,
        ReqMethod.TRAJECTORY_USAGE_GET,
        ReqMethod.TRAJECTORY_SUBJECT_GET,
        ReqMethod.TRAJECTORY_RAW_GET,
        ReqMethod.TRAJECTORY_ARCHIVE_OPEN,
        ReqMethod.TRAJECTORY_BLOB_READ,
        ReqMethod.TRAJECTORY_BLOB_CLOSE,
    },
)

_DIAGNOSIS_REQ_METHODS = frozenset(
    {
        ReqMethod.DIAGNOSIS_RUN,
        ReqMethod.DIAGNOSIS_LIST,
        ReqMethod.DIAGNOSIS_GET,
        ReqMethod.DIAGNOSIS_CANCEL,
        ReqMethod.DIAGNOSIS_DELETE,
        ReqMethod.DIAGNOSIS_TTSE_TRIGGER,
    },
)

_SERVER_PLAN_CONTROLLER = PlanModeController()
# Compatibility aliases for existing diagnostics/tests. Runtime semantics live
# in PlanModeController and are shared by AgentServer and process-style CLI.
_session_mode_sync_locks = _SERVER_PLAN_CONTROLLER.sync_locks

# Serialize switch owner preparation and acknowledgements per client
# connection. AgentServer handles WebSocket frames in independent tasks, so
# rapid navigation requests would otherwise race even on one socket.
_session_switch_locks: WeakValueDictionary[str, asyncio.Lock] = (
    WeakValueDictionary()
)


def get_session_switch_locks() -> WeakValueDictionary[str, asyncio.Lock]:
    """公开读取连接级会话切换锁表（handlers 用，避免 G.CLS.11）."""
    return _session_switch_locks


# Sessions that have successfully exited plan mode via exit_plan_mode tool.
# Set by _check_post_process_plan_exit, consumed by _ensure_code_mode_state
# to prevent TUI-race re-entrance to plan mode.
_plan_exited_sessions = _SERVER_PLAN_CONTROLLER.exited_sessions

# 本进程内曾进入过 plan 的 work 单 agent 会话。work 的准入面覆盖 IM / 定时任务 /
# CLI / Web work 的每一条普通消息，而其中绝大多数会话从未开过 Plan；有这个标记
# 才需要去同步 plan 状态。跨重启的情况另有一道判据（会话 metadata 里上一轮的
# canonical mode），见 ``_session_may_hold_plan_state``。
_plan_active_sessions = _SERVER_PLAN_CONTROLLER.active_sessions


def get_plan_active_sessions():
    """公开读取本进程 plan 活跃会话集合（handlers 用，避免 G.CLS.11）."""
    return _plan_active_sessions


def _renew_server_plan_controller() -> PlanModeController:
    """Create the plan-state owner for the next AgentServer lifecycle.

    The compatibility aliases are rebound together so handlers and diagnostics
    cannot retain state from the Runtime that has just been closed.
    """
    global _SERVER_PLAN_CONTROLLER
    global _session_mode_sync_locks
    global _plan_exited_sessions
    global _plan_active_sessions

    controller = PlanModeController()
    _SERVER_PLAN_CONTROLLER = controller
    _session_mode_sync_locks = controller.sync_locks
    _plan_exited_sessions = controller.exited_sessions
    _plan_active_sessions = controller.active_sessions
    return controller

# ``plan_entry_source`` 的合法取值，表示"用户这一条消息明确要求进入 plan"。
# 一次性字段：TUI 的 ``/plan`` 命令、Web 用户手动打开 Plan 开关后的第一条消息。
# ── 流式连接保活间隔：当 Agent 处理时间超过此阈值时，发送 keepalive chunk --
# 避免 ping_timeout 导致连接关闭。默认 10 秒，小于服务端 ping_timeout=20s。
_STREAM_KEEPALIVE_INTERVAL_SECONDS = 10.0
_STREAM_KEEPALIVE_STOP_TIMEOUT_SECONDS = 1.0
_MEMORY_HTTP_START_TIMEOUT = 5.0
# send_push 无活跃 Gateway 连接告警的汇总窗口（秒）
_PUSH_NO_GATEWAY_WARN_INTERVAL_S = 30.0


def _consume_keepalive_task_result(
    keepalive_task: asyncio.Task,
    request_id: str,
) -> None:
    """Observe an auxiliary keepalive result without replacing stream errors."""
    try:
        keepalive_task.result()
    except asyncio.CancelledError:
        return
    except WebSocketConnectionClosed:
        logger.info(
            "[AgentWebSocketServer] keepalive task stopped after connection closed: "
            "request_id=%s",
            request_id,
        )
    except Exception:  # pylint: disable=broad-exception-caught
        logger.exception(
            "[AgentWebSocketServer] keepalive task failed: request_id=%s",
            request_id,
        )


async def _stop_stream_keepalive(
    keepalive_task: asyncio.Task,
    keepalive_stop_event: asyncio.Event,
    stream_activity_event: asyncio.Event,
    request_id: str,
) -> None:
    """Stop an owned stream keepalive without blocking its owner indefinitely."""
    keepalive_stop_event.set()
    stream_activity_event.set()
    phase_timeout = _STREAM_KEEPALIVE_STOP_TIMEOUT_SECONDS / 2.0
    try:
        done, _ = await asyncio.wait(
            {keepalive_task},
            timeout=phase_timeout,
        )
        if keepalive_task not in done:
            logger.warning(
                "[AgentWebSocketServer] keepalive task did not stop cooperatively; "
                "cancelling: request_id=%s",
                request_id,
            )
            keepalive_task.cancel()
            done, _ = await asyncio.wait(
                {keepalive_task},
                timeout=phase_timeout,
            )
    except asyncio.CancelledError:
        if keepalive_task.done():
            _consume_keepalive_task_result(keepalive_task, request_id)
        else:
            keepalive_task.add_done_callback(
                lambda finished: _consume_keepalive_task_result(
                    finished,
                    request_id,
                )
            )
            keepalive_task.cancel()
        raise
    if keepalive_task not in done:
        logger.error(
            "[AgentWebSocketServer] keepalive task did not stop after bounded cleanup: "
            "request_id=%s timeout=%.3fs",
            request_id,
            _STREAM_KEEPALIVE_STOP_TIMEOUT_SECONDS,
        )
        keepalive_task.add_done_callback(
            lambda finished: _consume_keepalive_task_result(
                finished,
                request_id,
            )
        )
        return
    _consume_keepalive_task_result(keepalive_task, request_id)


_UNDELIVERED_ANSWER_ERRORS: tuple[type[Exception], ...] = (NoControlTargetError, ClientToolAnswerMismatch)


@dataclass(slots=True)
class _SessionMessageResumeState:
    """Stable mailbox identity while one user answer resumes a target turn."""

    message_id: str
    target_session_id: str
    waiting_user: bool = False


@dataclass(slots=True)
class TurnOutcomeTracker:
    """Classify Runtime events only when they contain a terminal signal."""

    saw_chat_final: bool = False
    saw_runtime_accepted: bool = False
    saw_team_input_accepted: bool = False
    waiting_user: bool = False
    saw_error: bool = False
    error: str = ""

    def observe(self, event: RuntimeEvent) -> None:
        event_type = event.event_type
        if event_type == "chat.final":
            self.saw_chat_final = True
        elif event_type == "runtime.accepted":
            self.saw_runtime_accepted = True
        elif event_type in {
            "team.input.accepted",
            "chat.processing_status_deferred",
        }:
            self.saw_team_input_accepted = True
        elif event_type in USER_INTERACTION_EVENTS:
            self.waiting_user = True
        if not event.ok or event_type in TERMINAL_ERROR_EVENT_TYPES:
            self.fail(self._event_error(event))

    def fail(self, error: str) -> None:
        self.saw_error = True
        if error:
            self.error = error

    def outcome(self) -> str:
        if self.saw_error:
            return "failed"
        if self.waiting_user:
            return "waiting_user"
        if self.saw_chat_final:
            return "succeeded"
        return "unknown"

    def unconfirmed_error(self) -> str:
        if self.saw_runtime_accepted:
            return "Runtime accepted the request without confirming completion"
        return "Runtime stream ended without confirming completion"

    @staticmethod
    def _event_error(event: RuntimeEvent) -> str:
        payload = event.payload if isinstance(event.payload, dict) else {}
        return str(payload.get("error") or payload.get("message") or "")


# Compat alias for in-module call sites.
_TurnOutcomeTracker = TurnOutcomeTracker


class StreamKeepalive:
    """Own the transport keepalive task for one streaming request."""

    def __init__(
        self,
        ws: Any,
        request: AgentRequest,
        send_lock: asyncio.Lock,
    ) -> None:
        self._ws = ws
        self._request = request
        self._send_lock = send_lock
        self._channel_id = request.channel_id or "default"
        self._stop_event = asyncio.Event()
        self._activity_event = asyncio.Event()
        self._task: asyncio.Task[None] | None = None

    def start(self) -> None:
        """Start sending keepalives while the stream is idle."""
        self._task = asyncio.create_task(
            self._run(),
            name=f"stream-keepalive:{self._request.request_id}",
        )

    def notify_activity(self, *, terminal: bool = False) -> None:
        """Restart the idle timer and optionally prevent future keepalives."""
        self._activity_event.set()
        if terminal:
            self._stop_event.set()

    def signal_stop(self) -> None:
        """Prevent new sends and wake an idle keepalive immediately."""
        self._stop_event.set()
        self._activity_event.set()

    async def stop(self) -> None:
        """Join the owned task within the configured total time budget."""
        self.signal_stop()
        if self._task is None:
            return
        await _stop_stream_keepalive(
            self._task,
            self._stop_event,
            self._activity_event,
            self._request.request_id,
        )

    async def _run(self) -> None:
        try:
            while not self._stop_event.is_set():
                try:
                    await asyncio.wait_for(
                        self._activity_event.wait(),
                        timeout=_STREAM_KEEPALIVE_INTERVAL_SECONDS,
                    )
                    self._activity_event.clear()
                except asyncio.TimeoutError:
                    if self._stop_event.is_set():
                        break
                    if self._activity_event.is_set():
                        continue
                    keepalive_chunk = AgentResponseChunk(
                        request_id=self._request.request_id,
                        channel_id=self._channel_id,
                        payload={"event_type": "keepalive"},
                        is_complete=False,
                    )
                    if keepalive_chunk.agent_ref is None:
                        keepalive_chunk.agent_ref = self._request.agent_ref
                    wire = encode_agent_chunk_for_wire(
                        keepalive_chunk,
                        response_id=self._request.request_id,
                        sequence=-1,
                    )
                    async with self._send_lock:
                        if self._stop_event.is_set():
                            break
                        if self._activity_event.is_set():
                            continue
                        await send_wire_payload(self._ws, wire)
                    logger.info(
                        "[AgentWebSocketServer] keepalive chunk 发送: request_id=%s",
                        self._request.request_id,
                    )
        except WebSocketConnectionClosed:
            logger.info(
                "[AgentWebSocketServer] keepalive 停止，WebSocket 已关闭: "
                "request_id=%s",
                self._request.request_id,
            )


# Compat alias for in-module call sites.
_StreamKeepalive = StreamKeepalive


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
        if is_team_mode(mode):
            channel_id = record.get("channel_id", "")
            if channel_id not in ("web", "tui"):
                return False
        return has_content or has_media

    event_type = record.get("event_type")
    if not event_type:
        return has_content
    return history_assistant_event_is_restorable(record)


def _todo_snapshot_session_fields(session_id: str) -> dict[str, str | None]:
    """Read locked session fields that decide where ``todo.json`` lives."""
    try:
        metadata = get_session_metadata(session_id, enable_writeback=False) or {}
    except Exception:
        metadata = {}
    if not isinstance(metadata, dict):
        metadata = {}
    project_dir = str(metadata.get("project_dir") or "").strip() or None
    work_mode = metadata.get("work_mode")
    mode = metadata.get("mode")
    return {
        "project_dir": project_dir,
        "work_mode": work_mode if isinstance(work_mode, str) else None,
        "mode": mode if isinstance(mode, str) else None,
    }


def _conversation_route(session_id: str) -> tuple[str, str]:
    """``(channel_id, owner_id)`` a client_gone resume of the conversation runs under."""
    metadata = get_session_metadata(session_id, enable_writeback=False) or {}
    return str(metadata.get("channel_id") or ""), str(metadata.get("user_id") or "")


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
        user_id=str(data.get("user_id") or "").strip(),
        agent_ref=data.get("agent_ref"),
    )


def _require_sandbox_supported() -> None:
    """Reject ``/sandbox`` commands on non-Linux hosts.

    jiuwenbox 底层依赖 Linux 专属能力 (bwrap / Landlock / Linux namespaces /
    ``PR_SET_CHILD_SUBREAPER`` 等), Windows / macOS 上无法实际拉起沙箱;
    ``jiuwenbox-server`` 自检也会在非 Linux 平台直接退出。 因此在 WS 命令
    入口前置拒绝, 让用户看到清晰 ``SANDBOX_BAD_REQUEST`` 错误, 而不是被
    "拉起子进程失败 / 端口连接超时" 之类的下游报错搪塞。

    Raises:
        ValueError: 当 ``sys.platform`` 不是以 ``"linux"`` 开头时。
    """
    if not sys.platform.startswith("linux"):
        raise ValueError(
            f"/sandbox is only supported on Linux (current platform: {sys.platform!r}); "
            "jiuwenbox depends on Linux-only kernel features (bwrap / Landlock / "
            "namespaces) and cannot run on Windows or macOS."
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


def _uses_projectless_task_workspace(
    params: dict[str, Any],
    channel_id: str,
) -> bool:
    """Return whether the request should use an isolated task workspace.

    TUI sends its launch directory as ``project_dir``/``cwd``.  That is an
    explicit project workspace even when the request mode resolves to
    ``agent`` or ``code``; only requests without either directory should use
    the Documents/JiuwenSwarm projectless task workspace.
    """
    for key in ("project_dir", "cwd"):
        value = params.get(key)
        if isinstance(value, (str, os.PathLike)) and str(value).strip():
            return False

    raw_work_mode = params.get("work_mode")
    if not isinstance(raw_work_mode, str) or raw_work_mode.strip().lower() not in {
        "code",
        "work",
    }:
        from jiuwenswarm.server.runtime.session.work_mode import (
            default_work_mode_for_channel,
        )

        raw_work_mode = default_work_mode_for_channel(channel_id)
    manager_mode, _, _ = resolve_agent_request_mode(
        params.get("mode", "agent"),
        work_mode=raw_work_mode,
    )
    return manager_mode in {"agent", "code"}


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
        "agent_type",  # injected by gateway for AgentOS routing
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
    """Compatibility alias for the shared Runtime plan controller."""
    PlanModeController.inject_activation_reminder(request)


class McpUpsertTypes(NamedTuple):
    """Add/update response ``type`` pair, grouped to satisfy the arg-count lint."""
    ok: str
    fail: str


# Key substrings whose presence marks a payload field as credential-like.
_MCP_KEY_SENSITIVE_SUBSTRINGS = frozenset({
    "api_key", "access_key", "secret_key", "project_id",
    "auth_code", "auth_token", "amap_key", "map_ak",
    "token", "authorization", "secret",
})


def _group_organization_owner_team_ids(session_id: str) -> set[str]:
    """Owner instances created for a swarm group chat.

    The session's own team stays the outer group team. The expert team that
    owns the organization is a different id, and the web timeline only keeps
    a team's replies in the main chat when that team is marked as owner.
    """
    if not str(session_id or "").strip():
        return set()
    try:
        from jiuwenswarm.server.runtime.group_service import (
            group_organization_owner_team_ids,
        )

        return group_organization_owner_team_ids(session_id)
    except Exception:
        logger.debug(
            "[AgentWebSocketServer] group organization lookup failed session_id=%s",
            session_id,
            exc_info=True,
        )
        return set()


def resolve_status_code_graph(config: dict | None, workspace: str) -> dict[str, object]:
    """Port agent_os's SDK-backed status; do not create an Agent to inspect it."""
    from jiuwenswarm.server.runtime.agent_adapter.code_graph_flags import (
        product_code_graph_config,
        resolve_code_graph_flags,
        rewrite_code_graph_limit_message,
    )

    if not resolve_code_graph_flags(config).enabled:
        return {"present": False, "state": "absent"}
    try:
        from openjiuwen.core.retrieval.code_graph.manager import get_code_graph_manager

        cfg = product_code_graph_config(config)
        stats = get_code_graph_manager(cfg).stats(workspace, config=cfg)
        if not isinstance(stats, dict):
            return {"present": False, "state": "absent"}
        payload = dict(stats)
        if payload.get("limit_exceeded"):
            payload["state"] = "unavailable"
        if payload.get("message"):
            payload["message"] = rewrite_code_graph_limit_message(payload["message"])
        return payload
    except Exception as exc:
        return {"present": False, "state": "unavailable", "message": str(exc)}


class _AppField:
    """把原来放在 WebSocket 服务器上的字段，转到进程工具箱里的同名数据。"""

    def __init__(self, name: str) -> None:
        self.name = name

    def __get__(self, obj: Any, objtype: type | None = None) -> Any:
        if obj is None:
            return self
        return getattr(obj._ensure_app_services(), self.name)

    def __set__(self, obj: Any, value: Any) -> None:
        setattr(obj._ensure_app_services(), self.name, value)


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

    # 这些名字还在，好让原来的代码和测试继续写 server._agent_manager。
    # 真正的数据在进程工具箱里，全进程这一份服务器只用一份。
    _runtime = _AppField("runtime")
    _agent_manager = _AppField("agent_manager")
    _session_message_service = _AppField("session_message_service")
    _scheduler_service = _AppField("scheduler_service")
    _scheduler_agent = _AppField("scheduler_agent")
    _jiuwenbox_runner = _AppField("jiuwenbox_runner")
    _session_stream_tasks = _AppField("session_stream_tasks")
    _model_cache = _AppField("model_cache")
    _default_model = _AppField("default_model")
    _tokenizer_service = _AppField("tokenizer_service")
    _tokenizer_warmup_tasks = _AppField("tokenizer_warmup_tasks")
    _image_modality_refresh_task = _AppField("image_modality_refresh_task")

    def _ensure_app_services(self) -> AppServices:
        """拿出这一份服务器共用的工具箱。还没有就现造一个。"""

        app = self.__dict__.get("_app_services")
        if app is None:
            app = AppServices()
            self.__dict__["_app_services"] = app
        if app.build_runtime is None:
            app.build_runtime = self._build_runtime
            app.plan_controller = _SERVER_PLAN_CONTROLLER
        return app

    @property
    def app_services(self) -> AppServices:
        """进程级工具箱。以后的 HTTP 应拿这一份，不要再新造一份。"""

        return self._ensure_app_services()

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
        # 当前 Gateway 连接，用于 send_push 主动推送
        self._current_ws: Any = None
        self._current_send_lock: asyncio.Lock | None = None
        # send_push 无连接告警限流：首条立即告警，之后按窗口汇总
        self._push_no_gateway_suppressed = 0
        self._push_no_gateway_warned_at: float | None = None
        self._acp_client_capabilities_by_ws: dict[int, dict[str, Any]] = {}
        # AgentServer and the process CLI share this transport-independent Runtime.
        # Keep the manager alias for legacy transport handlers.
        self._runtime = self._build_runtime(
            plan_controller=_SERVER_PLAN_CONTROLLER,
        )
        self._agent_manager = self._runtime.agent_manager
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
        # Gateway user-business RPCs execute in the current AgentServer's
        # injected data directory. Register adapters once per server; request
        # dispatch occurs before the legacy handler chain below.
        self._jiuwenmate_web = JiuwenMateWebAdapter(
            push=self.send_push,
            inspect_feishu_group=self._inspect_feishu_group,
            dingtalk_group_status=lambda ns, agent, app: (
                self._dingtalk_group_poller.status(ns, agent, app) if self._dingtalk_group_poller is not None
                else {'status': 'unavailable', 'group_count': 0}
            ),
        )
        self._adapter_registry = AdapterRegistry()
        for adapter in (
            VoiceTaskServerAdapter(self._agent_manager.session_has_pending_interrupt, self._execution_runtime),
            SessionAdapter(),
            WorkspaceFileAdapter(),
            MemoryAdapter(),
            ProjectAdapter(runtime_probe=self._execution_runtime),
            DesignerAdapter(),
            HarmonyOSAdapter(),
            ConfigAdapter(on_config_saved=self._reload_after_config_save),
            WebUIDispatchAdapter(),
            PackageManagementAdapter(),
            MultimodalConfigAdapter(on_config_saved=self._reload_after_config_save),
            self._jiuwenmate_web,
        ):
            self._adapter_registry.register(adapter)
        self._ensure_app_services().adapter_registry = self._adapter_registry
        # AgentServer-side tokenizer cache/download service. The Gateway only
        # persists model profiles and notifies this process to refresh them.
        self._tokenizer_service = TokenizerService()
        # Tokenizer downloads are best-effort background work. Context creation
        # is local-only and falls back to string length while these tasks run.
        self._tokenizer_warmup_tasks: set[asyncio.Task] = set()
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
        self._jiuwenbox_runner = JiuwenBoxRunner.instance()
        # AgentServer 内唯一持有的进程内 PersonalContext Host；Context Rail 使用同一固定目录。
        self._personal_context_host = PersonalContextHostAPI(
            home=get_user_workspace_dir() / ".personal_context",
        )
        self._personal_context_start_task: asyncio.Task[None] | None = None
        self._sandbox_start_task: asyncio.Task[None] | None = None
        # checkpointer 后台预热任务 (start() 里 fire-and-forget, stop() 时 cancel)
        self._checkpointer_warmup_task: Optional[asyncio.Task] = None
        self._memory_start_cancelled = ThreadEvent()
        # 首次 /v1/search 的索引冷启动一次, 放在启动后台而不是首条用户消息里
        self._memory_warmup_task: Optional[asyncio.Task] = None
        self._team_session_reconcile_task: Optional[asyncio.Task] = None
        # MCP 连接缓存预热任务 (同上, 建 Runner.resource_mgr 供首轮对话命中)
        self._mcp_prewarm_task: Optional[asyncio.Task] = None
        # 图像模态探针重探任务 (模型配置变更时拉起, stop() 时 cancel)
        self._image_modality_refresh_task: Optional[asyncio.Task] = None
        # Archive service for session/project lifecycle management
        self._archive_service = None
        self._login_credential_refresh_task: Optional[asyncio.Task] = None
        self._on_runtime_ready: Any = None
        self._on_runtime_warmup_retry: Any = None
        self._on_runtime_failed: Any = None
        self._on_runtime_capabilities: Any = None
        self._on_execution_min_ready: Any = None
        self._execution_minimum_observed = False
        self._preparation_registry: Any = None
        self._startup_preparation_tokens: set = set()
        get_acp_output_manager().set_send_push_callback(
            lambda msg: asyncio.create_task(self.send_push(msg))
        )
        set_conversation_access(
            lambda session_id: self._execution_runtime().pending_interactions(session_id),
            lambda: self._execution_runtime().sessions_awaiting_answers(),
            _conversation_route,
            self._answer_calls_no_client_runs,
            self.send_push,
        )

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

    def _set_ws_acp_client_capabilities(self, ws: Any, capabilities: dict[str, Any] | None) -> None:
        key = self._ws_capabilities_key(ws)
        if isinstance(capabilities, dict):
            self._acp_client_capabilities_by_ws[key] = dict(capabilities)
        else:
            self._acp_client_capabilities_by_ws.pop(key, None)

    def set_acp_client_capabilities(
        self, connection_id: str | int, capabilities: Any
    ) -> None:
        """按连接编号记下 ACP 客户端能力（ServerContext 公开入口）."""
        key = int(connection_id)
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
            from jiuwenswarm.observability.gateway_hints import (
                trajectory_gateway_hint_bridge,
            )

            trajectory_gateway_hint_bridge.notify_available()
        except Exception:
            logger.debug("[AgentWebSocketServer] trajectory hint wakeup failed", exc_info=True)

    async def on_gateway_disconnect(self, ws: Any, remote: Any) -> None:
        """Runtime-side cleanup when Front drops the Gateway connection."""
        owns_current_connection = self._current_ws is ws
        if owns_current_connection:
            self._current_ws = None
            self._current_send_lock = None
            await self._session_message_service.set_available(False)
        self._clear_ws_acp_client_capabilities(ws)
        try:
            await self._execution_runtime().cancel_all_inflight_work(
                reason=f"[gateway ws closed {remote}] ",
                exclude_session_ids=(
                    self._heartbeat_runtime.execution.active_session_ids()
                ),
            )
        except Exception:
            logger.exception("[AgentWebSocketServer] cancel_all_inflight_work failed")
        try:
            await self._stop_scheduler()
        except Exception:
            logger.exception("[AgentWebSocketServer] scheduler stop failed")
        await self._stop_expert_streams()
        self._session_stream_tasks.clear()

    async def start(self, *, bind_transport: bool = False) -> None:
        """Start Runtime services. Production Front owns the listen socket.

        ``bind_transport=True`` is the test/compat entry only. AgentServer
        main always calls ``bind_transport=False`` so there is a single
        Gateway-facing port.
        """
        if bind_transport:
            logger.warning(
                "[AgentWebSocketServer] bind_transport=True is a test/compat "
                "entry; production listens through AgentServer Front"
            )
        if bind_transport and self._server is not None:
            logger.warning("[AgentWebSocketServer] 服务端已在运行")
            return
        if not bind_transport and self._runtime_services_started:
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
        else:
            self._server = None
        self._runtime_services_started = True
        start_client_attachment_sweep()
        await self._start_recommendation_host()
        self._runtime_push_handler = self.send_push
        self._previous_runtime_push_handler = install_runtime_push_handler(
            self._runtime_push_handler
        )
        logger.info(
            "[AgentWebSocketServer] 已启动: ws://%s:%s", self._host, self._port
        )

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

        # 端口已 listen, 后台预热 checkpointer, 不阻塞启动与握手.
        # _checkpointer_warmup_task 供 shutdown 时 cancel, 避免任务悬挂.
        memory_start_cancelled = ThreadEvent()
        self._memory_start_cancelled = memory_start_cancelled

        async def _start_runtime() -> None:
            from jiuwenswarm.server.runtime.managed_memory_http import start_bundled_memory_http

            async def start_memory() -> None:
                try:
                    await asyncio.to_thread(start_bundled_memory_http, cancelled=memory_start_cancelled)
                except Exception as exc:  # noqa: BLE001
                    logger.warning("[AgentWebSocketServer] built-in memory HTTP startup failed (%s)",
                                   type(exc).__name__)

            memory_start = asyncio.create_task(start_memory(), name="memory-http-start")
            try:
                await asyncio.wait_for(asyncio.shield(memory_start), timeout=_MEMORY_HTTP_START_TIMEOUT)
            except TimeoutError:
                logger.warning("[AgentWebSocketServer] memory HTTP is still starting; continuing Runtime startup")
            retry_delay = 1.0
            while True:
                try:
                    phase_started = time.monotonic()
                    await self._runtime.start()
                    logger.info("[Worker] preparation stage=runtime_start duration_ms=%.3f",
                                (time.monotonic() - phase_started) * 1000)
                    phase_started = time.monotonic()
                    await self._heartbeat_runtime.start()
                    logger.info("[Worker] preparation stage=heartbeat_start duration_ms=%.3f",
                                (time.monotonic() - phase_started) * 1000)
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

                from jiuwenswarm.server.runtime.managed_memory_http import (
                    warm_bundled_memory_http,
                )

                async def _warm_memory_after_start() -> None:
                    # The 5s startup budget is not a readiness guarantee; wait
                    # for the listener so a slow start still warms the index.
                    try:
                        await asyncio.shield(memory_start)
                    except asyncio.CancelledError:
                        raise
                    except Exception:  # noqa: BLE001 - memory startup is optional
                        return
                    await warm_bundled_memory_http()

                self._memory_warmup_task = asyncio.create_task(
                    _warm_memory_after_start(), name="memory-http-warmup",
                )

                from jiuwenswarm.enterprise.team.session_cleanup import (
                    bind_startup_sweep,
                    run_startup_sweep,
                )

                self._team_session_reconcile_task = asyncio.create_task(
                    run_startup_sweep(), name="team-session-reconcile",
                )
                bind_startup_sweep(self._team_session_reconcile_task)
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
                    "(will lazy-connect on first chat): %s", exc,
                )
                return False

        # 端口已 listen, 后台预热 connected MCP 的进程级连接缓存, 不阻塞启动与握手.
        preparation.register("mcp", _warmup_mcp_connections,
                             imports=("jiuwenswarm.common.mcp_config",))
        self._mcp_prewarm_task = preparation.start("mcp")
        preparation.register("personal_context", self._start_personal_context_best_effort)
        self._personal_context_start_task = preparation.start("personal_context")
        preparation.register("symphony", self._start_symphony_recovery,
                             imports=("jiuwenswarm.common.symphony_config",))
        # 登录模型的 id_token 一小时过期：在用且快过期的，请Gateway续期后推回来

        async def _start_login_refresh() -> None:
            from jiuwenswarm.common.auth.login_credentials import run_refresh_requests
            from jiuwenswarm.common.auth.remote_config import warm_up_in_background

            warm_up_in_background()
            self._login_credential_refresh_task = asyncio.create_task(
                run_refresh_requests(self.send_push), name="login-credential-refresh",
            )

        preparation.register("login_refresh", _start_login_refresh,
                             imports=("jiuwenswarm.common.auth.login_credentials",
                                      "jiuwenswarm.common.auth.remote_config"))
        # WS 监听已经开放, 现在按 config.yaml::sandbox 的 runtime.enabled +
        # startup_mode 决定要不要自动把 jiuwenbox 子进程也拉起来。失败不阻塞
        # 启动 (用户依然可以在 TUI 里跑 /sandbox enable 重试)。
        preparation.register("sandbox", self._bootstrap_internal_jiuwenbox)
        self._sandbox_start_task = preparation.start("sandbox")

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
            coro = warm_image_modality_cache(get_config(), reason=reason, report_status=True)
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
            # 非 Linux 平台直接跳过 auto-start: jiuwenbox 依赖 bwrap / Landlock /
            # 命名空间, Windows / macOS 起不来; 即便 spawn 成功后续 /sandbox 命
            # 令也会被 :func:`_require_sandbox_supported` 拒掉, 留着只会浪费一
            # 次失败的子进程启动。
            if not sys.platform.startswith("linux"):
                logger.info(
                    "[AgentWebSocketServer] skipping jiuwenbox auto-start: "
                    "/sandbox is only supported on Linux (current platform: %r)",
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
            endpoint = get_sandbox_endpoint()
            url = endpoint.get("url") or "http://127.0.0.1:8321"
            sandbox_type = endpoint.get("type") or "jiuwenbox"
            # ADX 工具环境不需要本机 jiuwenbox 进程; 仅通过 config 启用 SysOperation。
            if str(sandbox_type).strip().lower() == "adx-environment":
                logger.info(
                    "[AgentWebSocketServer] sandbox.type=adx-environment, skipping "
                    "jiuwenbox auto-start (tool lifecycle is managed through ADX)"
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
                    "%s:%d (policy=%s); 进 TUI 跑 /sandbox enable 重试。"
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
        """Stop the remote service and prepare a fresh Runtime for restart.

        The current Runtime is permanently closed. After shutdown this server
        owns a new Runtime/AgentManager pair, so a later start() restores the
        established Gateway/WebSocket service contract. Callers must not retain
        the pre-stop Runtime instance. If Runtime close is rejected before any
        resources are released, the original Runtime is retained and the error
        is propagated so its unfinished operation can be finalized before a
        retry.
        """
        try:
            await self._stop_main_services()
        finally:
            await self._stop_personal_context_best_effort()

    async def _stop_main_services(self) -> None:
        """Stop AgentServer-owned services before optional host cleanup."""
        self._memory_start_cancelled.set()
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
        close_client_attachments()
        await self._stop_recommendation_host()
        from jiuwenswarm.server.runtime.memory_portal import close_memory_portal_services

        await close_memory_portal_services()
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
        jiuwenmate_web = getattr(self, "_jiuwenmate_web", None)
        if jiuwenmate_web is not None:
            await jiuwenmate_web.aclose()
        await self._heartbeat_runtime.stop()
        # 同理取消 MCP 连接缓存预热任务.
        team_reconcile = self._team_session_reconcile_task
        self._team_session_reconcile_task = None
        if team_reconcile is not None and not team_reconcile.done():
            team_reconcile.cancel()
            try:
                await team_reconcile
            except asyncio.CancelledError:
                pass
            except Exception as exc:  # noqa: BLE001
                logger.warning("[AgentWebSocketServer] team reconcile cancel failed: %s", exc)
        mcp_prewarm = self._mcp_prewarm_task
        self._mcp_prewarm_task = None
        if mcp_prewarm is not None and not mcp_prewarm.done():
            mcp_prewarm.cancel()
            try:
                await mcp_prewarm
            except asyncio.CancelledError:
                pass
            except Exception as exc:  # noqa: BLE001
                logger.warning("[AgentWebSocketServer] MCP prewarm cancel failed: %s", exc)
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
                    "[AgentWebSocketServer] image modality refresh cancel failed: %s", exc
                )
        had_server = self._server is not None
        runtime_only = self._runtime_services_started and not had_server
        if had_server:
            self._server.close()
            await self._server.wait_closed()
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
            # Do not discard an open Runtime after a fail-fast close.  An
            # unfinished two-phase provision still needs its original owner to
            # commit or abort it before shutdown can be retried.
            if runtime_close_completed or closing_runtime.closed:
                from jiuwenswarm.server.runtime.managed_memory_http import managed_memory_http

                try:
                    await asyncio.to_thread(managed_memory_http.stop)
                except Exception:  # noqa: BLE001
                    logger.warning("[AgentWebSocketServer] managed memory HTTP shutdown failed")
                # AgentRuntime is intentionally one-shot for process-style CLI
                # commands. AgentServer historically supports start after stop,
                # so prepare a fresh Runtime, manager and plan-state owner for
                # its next lifecycle. Plan state is process-local and must not
                # cross a completed stop/start boundary.
                plan_controller = _renew_server_plan_controller()
                self._runtime = self._build_runtime(
                    plan_controller=plan_controller,
                )
                self._agent_manager = self._runtime.agent_manager
                self._heartbeat_runtime = HeartbeatRailRuntime(self)
                self._runtime.set_admission_controller(
                    self._heartbeat_runtime.admission
                )
                self._runtime.set_session_delete_lifecycle(
                    self._heartbeat_runtime
                )
                self._agent_manager.set_heartbeat_service(
                    self._heartbeat_runtime
                )
                self._install_session_message_service()
                self._adapter_registry = AdapterRegistry()
                for adapter in (
                    VoiceTaskServerAdapter(self._agent_manager.session_has_pending_interrupt, self._execution_runtime),
                    SessionAdapter(),
                    WorkspaceFileAdapter(),
                    MemoryAdapter(),
                    ProjectAdapter(runtime_probe=self._execution_runtime),
                    DesignerAdapter(),
                    HarmonyOSAdapter(),
                    ConfigAdapter(on_config_saved=self._reload_after_config_save),
                    WebUIDispatchAdapter(),
                    PackageManagementAdapter(),
                    MultimodalConfigAdapter(on_config_saved=self._reload_after_config_save),
                    self._jiuwenmate_web,
                ):
                    self._adapter_registry.register(adapter)
                self._ensure_app_services().adapter_registry = self._adapter_registry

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
            await self._jiuwenbox_runner.stop()
        except Exception as exc:  # noqa: BLE001
            logger.warning("[AgentWebSocketServer] jiuwenbox_runner.stop failed: %s", exc)
        if runtime_close_error is not None and (
            not isinstance(runtime_close_error, Exception)
            or not closing_runtime.closed
        ):
            raise runtime_close_error
        self._runtime_services_started = False
        logger.info("[AgentWebSocketServer] 已停止")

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

    async def _inspect_feishu_group(
        self, app_id: str, chat_id: str, message_ids: tuple[str, ...] = (),
    ) -> dict[str, object]:
        """Ask the owning Gateway to verify current membership; never authorize from history alone."""
        from uuid import uuid4

        query_id = uuid4().hex
        waiters = getattr(self, "_feishu_group_waiters", None)
        if waiters is None:
            waiters = self._feishu_group_waiters = {}
        future = asyncio.get_running_loop().create_future()
        waiters[query_id] = (future, app_id, chat_id, bool(message_ids))
        try:
            sent = await self.send_push({"request_id": f"jm11_{query_id}", "channel_id": "feishu", "payload": {
                "event_type": "jiuwenmate.group.inspect", "query_id": query_id, "app_id": app_id, "chat_id": chat_id,
                "message_ids": list(message_ids),
            }})
            if not sent:
                return {"status": "unknown"}
            return await asyncio.wait_for(future, timeout=25)
        except TimeoutError:
            return {"status": "unknown"}
        finally:
            waiters.pop(query_id, None)

    async def _handle_feishu_group_response(self, ws, request, send_lock) -> None:
        params = request.params if isinstance(request.params, dict) else {}
        pending = getattr(self, "_feishu_group_waiters", {}).get(params.get("query_id"))
        ok = bool(pending and (pending[1], pending[2]) == (params.get("app_id"), params.get("chat_id"))
                  and params.get("status") in ({"ok", "unknown"} if pending[3] else {"active", "left", "unknown"}))
        if ok and not pending[0].done():
            pending[0].set_result(dict(params))
        response = AgentResponse(request_id=request.request_id, channel_id=request.channel_id, ok=ok,
                                 payload={"accepted": ok})
        async with send_lock:
            await send_wire_payload(ws, encode_agent_response_for_wire(response, response_id=request.request_id))

    async def _send_thinking_notice(self, job: dict[str, object]) -> None:
        """Ask Gateway to show one waiting line on the request's own channel."""
        idempotency_key = job.get("idempotency_key")
        channel = job.get("channel")
        if not isinstance(idempotency_key, str) or not idempotency_key.strip():
            return
        if not isinstance(channel, str) or not channel.strip() or channel == "web":
            return
        waiters = getattr(self, "_thinking_notice_waiters", None)
        if waiters is None:
            waiters = self._thinking_notice_waiters = {}
        if idempotency_key in waiters:
            return
        waiter = asyncio.get_running_loop().create_future()
        waiters[idempotency_key] = waiter
        payload: dict[str, object] = {
            "event_type": "jiuwenmate.thinking_notice",
            "channel": channel,
            "app_id": job.get("app_id"),
            "chat_id": job.get("chat_id"),
            "source_message_id": job.get("source_message_id"),
            "idempotency_key": idempotency_key,
            "text": job.get("text"),
        }
        if "is_direct_message" in job:
            payload["is_direct_message"] = job["is_direct_message"]
        push = {
            "request_id": f"jm23_{idempotency_key}",
            "channel_id": channel,
            "payload": payload,
        }
        from jiuwenswarm.server.jiuwenmate.delivery_service import GATEWAY_ACK_TIMEOUT

        try:
            if not await self.send_push(push):
                logger.warning("[JiuwenMate] thinking notice was not pushed: key=%s", idempotency_key)
                return
            try:
                result = await asyncio.wait_for(asyncio.shield(waiter), timeout=GATEWAY_ACK_TIMEOUT)
            except TimeoutError:
                logger.warning("[JiuwenMate] thinking notice ACK timed out: key=%s", idempotency_key)
                return
            if result.get("outcome") != "delivered":
                logger.warning(
                    "[JiuwenMate] thinking notice was not delivered: key=%s outcome=%s",
                    idempotency_key,
                    result.get("outcome"),
                )
        finally:
            if waiters.get(idempotency_key) is waiter:
                waiters.pop(idempotency_key, None)

    async def _handle_thinking_notice_ack(
        self,
        ws: Any,
        request: AgentRequest,
        send_lock: asyncio.Lock,
    ) -> None:
        """Resolve the in-flight waiting line. It is not a final result delivery."""
        params = request.params if isinstance(request.params, dict) else {}
        key = params.get("idempotency_key")
        waiters = getattr(self, "_thinking_notice_waiters", {})
        waiter = waiters.get(key) if isinstance(key, str) else None
        if waiter is not None and not waiter.done():
            waiter.set_result(dict(params))
        response = AgentResponse(
            request_id=request.request_id,
            channel_id=request.channel_id,
            ok=waiter is not None,
            payload={"accepted": waiter is not None},
            metadata=request.metadata,
        )
        async with send_lock:
            await send_wire_payload(ws, encode_agent_response_for_wire(response, response_id=request.request_id))

    async def _send_result_delivery(self, job: dict[str, object]) -> dict[str, object]:
        """Push one durable Feishu result to Gateway and await its platform receipt."""
        delivery_id = job.get("delivery_id")
        if not isinstance(delivery_id, str) or not delivery_id.strip():
            return {"outcome": "failed", "error_code": "DELIVERY_ID_MISSING"}
        if delivery_id in self._result_delivery_waiters:
            return {
                "delivery_id": delivery_id,
                "stage": "send",
                "outcome": "unknown",
                "error_code": "DELIVERY_ALREADY_IN_FLIGHT",
            }

        waiter = asyncio.get_running_loop().create_future()
        self._result_delivery_waiters[delivery_id] = waiter
        push = {
            "request_id": f"jm09_{delivery_id}",
            "channel_id": job.get("channel", "feishu"),
            "payload": {
                "event_type": "jiuwenmate.delivery.send",
                "is_direct_message": job.get("is_direct_message", False),
                "delivery_id": delivery_id,
                "stage": "send",
                "app_id": job.get("app_id"),
                "chat_id": job.get("target_id"),
                "source_message_id": job.get("source_message_id"),
                "source_reply_to": job.get("source_reply_to"),
                "idempotency_key": job.get("idempotency_key"),
                "text": job.get("text"),
                "channel": job.get("channel"),
                "operation": job.get("operation", "send"),
            },
        }
        mentions = job.get("mention_targets")
        if isinstance(mentions, list) and mentions:
            push["payload"]["mention_targets"] = mentions
        if isinstance(job.get("file"), dict):
            push["payload"]["file"] = dict(job["file"])
        from jiuwenswarm.server.jiuwenmate.delivery_service import GATEWAY_ACK_TIMEOUT, GATEWAY_FILE_ACK_TIMEOUT

        ack_timeout = GATEWAY_FILE_ACK_TIMEOUT if "file" in push["payload"] else GATEWAY_ACK_TIMEOUT
        try:
            if not await self.send_push(push):
                return {
                    "delivery_id": delivery_id,
                    "stage": "send",
                    "outcome": "pending",
                    "error_code": "GATEWAY_UNAVAILABLE",
                }
            try:
                return await asyncio.wait_for(asyncio.shield(waiter), timeout=ack_timeout)
            except TimeoutError:
                return {
                    "delivery_id": delivery_id,
                    "stage": "send",
                    "outcome": "unknown",
                    "error_code": "ACK_TIMEOUT",
                }
        finally:
            if self._result_delivery_waiters.get(delivery_id) is waiter:
                self._result_delivery_waiters.pop(delivery_id, None)

    async def _handle_result_delivery_ack(
        self,
        ws: Any,
        request: AgentRequest,
        send_lock: asyncio.Lock,
    ) -> None:
        """Persist the Gateway receipt before resolving the in-flight sender."""
        manager = getattr(self, "_feishu_agent_manager", None)
        delivery_service = getattr(manager, "result_delivery_service", None)
        params = request.params if isinstance(request.params, dict) else {}
        response_payload: dict[str, Any]
        ok = delivery_service is not None
        if delivery_service is None:
            response_payload = {"error": "JM-09 delivery service is unavailable"}
        else:
            try:
                row = await delivery_service.apply_ack(params)
                response_payload = {"status": row.get("status"), "delivery_id": params.get("delivery_id")}
                delivery_id = params.get("delivery_id")
                waiter = self._result_delivery_waiters.get(delivery_id) if isinstance(delivery_id, str) else None
                if waiter is not None and not waiter.done():
                    waiter.set_result(dict(params))
            except Exception as exc:
                ok = False
                response_payload = {"error": "invalid or unpersistable delivery ACK", "error_type": type(exc).__name__}

        response = AgentResponse(
            request_id=request.request_id,
            channel_id=request.channel_id,
            ok=ok,
            payload=response_payload,
            metadata=request.metadata,
        )
        wire = encode_agent_response_for_wire(response, response_id=request.request_id)
        async with send_lock:
            await send_wire_payload(ws, wire)

    async def _suspend_kv_cache(self) -> None:
        """Detach KVC locally without sending management requests during stop."""
        owner = getattr(self, "_kv_cache_application_owner", None)
        if owner is None:
            return
        try:
            await owner.suspend()
        except Exception:
            logger.warning("KVC application suspend failed; continue shutdown", exc_info=True)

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

    # ---------- 连接处理 ----------

    async def _connection_handler(self, ws: Any) -> None:
        """处理单个 Gateway WebSocket 连接，同一连接可并发处理多个请求."""
        remote = ws.remote_address
        logger.info("[AgentWebSocketServer] 新连接: %s", remote)

        send_lock = asyncio.Lock()
        self._current_ws = ws
        self._current_send_lock = send_lock
        session_message_service = getattr(self, "_session_message_service", None)

        # 发送 connection.ack 事件，通知 Gateway 服务端已就绪
        try:
            ack_frame = {
                "type": "event",
                "event": "connection.ack",
                "payload": {
                    "status": "ready",
                    "heartbeat_job_owner": "agentserver",
                    "heartbeat_job_protocol": self._heartbeat_runtime.protocol_version,
                    "heartbeat_job_ready": self._heartbeat_runtime.is_available,
                },
            }
            await send_wire_payload(ws, ack_frame)
            if session_message_service is not None:
                await session_message_service.set_available(True)
            logger.info("[AgentWebSocketServer] 已发送 connection.ack: %s", remote)
        except Exception as e:
            logger.warning("[AgentWebSocketServer] 发送 connection.ack 失败: %s", e)

        tasks: set[asyncio.Task] = set()

        try:
            async for raw in ws:
                task = asyncio.create_task(self._handle_message(ws, raw, send_lock))
                tasks.add(task)
                task.add_done_callback(tasks.discard)
        except WebSocketConnectionClosed as e:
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
                    describe_ws_peer(ws),
                    describe_ws_exception(e),
                ),
            )
        except Exception as e:
            logger.exception("[AgentWebSocketServer] 连接处理异常 (%s): %s", remote, e)
        finally:
            owns_current_connection = self._release_current_connection(ws)
            if owns_current_connection and session_message_service is not None:
                await session_message_service.set_available(False)
            self._clear_ws_acp_client_capabilities(ws)
            connection_tasks = list(tasks)
            for task in connection_tasks:
                if not task.done():
                    task.cancel()
            if owns_current_connection:
                # Gateway 进程退出/端口关闭时，必须先取消各 session 内流式生产者（SessionManager）
                # 并中止 DeepAgent 内层循环；否则仅等待 _handle_message 任务结束会一直阻塞到任务自然完成。
                try:
                    await self._execution_runtime().cancel_all_inflight_work(
                        reason=f"[gateway ws closed {remote}] ",
                        exclude_session_ids=(
                            self._heartbeat_runtime.execution.active_session_ids()
                        ),
                    )
                except Exception:
                    logger.exception(
                        "[AgentWebSocketServer] cancel_all_inflight_work failed"
                    )
                # Stop scheduler on server shutdown
                try:
                    await self._stop_scheduler()
                except Exception:
                    logger.exception("[AgentWebSocketServer] scheduler stop failed")
            if connection_tasks:
                await asyncio.gather(*connection_tasks, return_exceptions=True)
            if owns_current_connection:
                await self._stop_expert_streams()
                self._session_stream_tasks.clear()

    async def _dispatch_gateway_adapter_request(
        self,
        ws: Any,
        request: AgentRequest,
        send_lock: asyncio.Lock,
    ) -> bool:
        """Dispatch migrated Gateway user-business RPCs to their adapters.

        The registry is intentionally checked before the legacy handler chain:
        AgentOS requests must operate on this process's injected user directory.
        A small set of legacy handlers is retained when it owns runtime cleanup.
        """
        if request.req_method is None or request.req_method in _GATEWAY_ADAPTER_LEGACY_METHODS:
            return False
        registry = getattr(self, "_adapter_registry", None)
        if registry is None:
            return False
        adapter = registry.get(request.req_method.value)
        if adapter is None:
            return False
        try:
            response = await adapter.handle(request)
            if (request.req_method in {
                ReqMethod.JIUWENMATE_DINGTALK_AUTH_STATUS, ReqMethod.JIUWENMATE_DINGTALK_AUTH_POLL,
                ReqMethod.JIUWENMATE_DINGTALK_AUTH_BEGIN,
            } and response.ok and isinstance(response.payload, dict)):
                auth = response.payload.get('dingtalk_auth') or response.payload.get('authorization')
                if isinstance(auth, dict) and auth.get('status') == 'connected':
                    try:
                        # A first binding can be added after startup, before any bot callback exists.
                        await self._ensure_persistent_group_fanout()
                    except Exception as exc:
                        logger.warning('DingTalk authorized group runtime startup failed (%s)', type(exc).__name__)
        except Exception as exc:  # noqa: BLE001
            logger.exception(
                "[AgentWebSocketServer] Gateway adapter failed: request_id=%s method=%s",
                request.request_id,
                request.req_method.value,
            )
            response = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=False,
                payload={"error": str(exc), "code": "INTERNAL_ERROR"},
                metadata=request.metadata,
            )
        # The mailbox belongs to this AgentServer, not the metadata adapter.
        if (
            request.req_method == ReqMethod.SESSION_GET_METADATA
            and request.channel_id == "web"
            and response.ok
        ):
            service = getattr(self, "_session_message_service", None)
            if service is not None and isinstance(response.payload, dict):
                try:
                    params = request.params if isinstance(request.params, dict) else {}
                    session_id = str(params.get("session_id") or "")
                    queue_state = await service.queue_state_for_target(
                        session_id, request.user_id,
                    )
                    response.payload["queued_session_messages"] = queue_state["messages"]
                    response.payload["can_continue_queued_session_messages"] = bool(
                        queue_state.get("can_continue_queued")
                    )
                except Exception:
                    logger.warning(
                        "[AgentWebSocketServer] queue snapshot failed: session_id=%s",
                        session_id,
                        exc_info=True,
                    )
        if getattr(response, "agent_ref", None) is None:
            response.agent_ref = request.agent_ref
        wire = encode_agent_response_for_wire(response, response_id=request.request_id)
        async with send_lock:
            await send_wire_payload(ws, wire)
        return True

    async def _handle_gateway_cron_callback(
        self,
        ws: Any,
        request: AgentRequest,
        send_lock: asyncio.Lock,
    ) -> bool:
        """Consume Gateway-owned cron callbacks without creating a chat turn."""
        if request.req_method not in {
            ReqMethod.CRON_JOBS_SYNC,
            ReqMethod.CRON_COMMAND_ACK,
            ReqMethod.CRON_RUN_NOW_ACK,
        }:
            return False

        params = request.params if isinstance(request.params, dict) else {}
        from jiuwenswarm.agents.harness.common.tools.cron.cron_tools import (
            install_gateway_jobs_snapshot,
            resolve_gateway_cron_command_ack,
            resolve_gateway_run_ack,
        )

        if request.req_method == ReqMethod.CRON_JOBS_SYNC:
            install_gateway_jobs_snapshot(
                params.get("jobs", []), user_id=request.user_id
            )
        elif request.req_method == ReqMethod.CRON_COMMAND_ACK:
            resolve_gateway_cron_command_ack(
                str(params.get("command_id") or ""),
                {"data": params.get("data")},
            )
        else:
            resolve_gateway_run_ack(
                str(params.get("ack_request_id") or ""),
                str(params.get("run_id") or ""),
            )

        response = AgentResponse(
            request_id=request.request_id,
            channel_id=request.channel_id,
            ok=True,
            payload={"status": "ok"},
            metadata=request.metadata,
            agent_ref=request.agent_ref,
        )
        wire = encode_agent_response_for_wire(response, response_id=request.request_id)
        async with send_lock:
            await send_wire_payload(ws, wire)
        return True

    async def _handle_message(self, ws: Any, raw: str | bytes, send_lock: asyncio.Lock) -> None:
        """解析一条 JSON 请求并分发到 IAgentServer 处理."""
        try:
            data = json.loads(raw)
        except json.JSONDecodeError as e:
            wire = encode_json_parse_error_wire(
                request_id="",
                channel_id="",
                message=f"JSON 解析失败: {e}",
            )
            try:
                async with send_lock:
                    await send_wire_payload(ws, wire)
            except WebSocketConnectionClosed as send_exc:
                logger.info(
                    "[AgentWebSocketServer] WebSocket 已关闭，JSON 解析错误未发送: %s",
                    format_ws_diagnostics(
                        {"json_error": str(e)},
                        describe_ws_peer(ws),
                        describe_ws_exception(send_exc),
                    ),
                )
            return

        from jiuwenswarm.server.front.protocol import unsupported_method_wire

        if isinstance(data, dict):
            method = data.get("method")
            if method is None:
                method = data.get("req_method")
            error_wire = unsupported_method_wire(
                method,
                request_id=data.get("request_id"),
                channel_id=data.get("channel") or data.get("channel_id"),
            )
            if error_wire is not None:
                async with send_lock:
                    await send_wire_payload(ws, error_wire)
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
            if isinstance(jw, dict) and jw.get(E2A_FALLBACK_FAILED_KEY):
                legacy = jw.get(E2A_LEGACY_AGENT_REQUEST_KEY)
                logger.warning(
                    "[E2A][fallback] using legacy_agent_request request_id=%s",
                    env.request_id,
                )
                if not isinstance(legacy, dict):
                    raise ValueError("legacy_agent_request missing or not a dict")
                error_wire = unsupported_method_wire(
                    legacy.get("req_method"),
                    request_id=legacy.get("request_id"),
                    channel_id=legacy.get("channel_id"),
                )
                if error_wire is not None:
                    async with send_lock:
                        await send_wire_payload(ws, error_wire)
                    return
                request = _payload_to_request(legacy)
            else:
                logger.info(
                    "[E2A][in] request_id=%s channel=%s method=%s is_stream=%s",
                    env.request_id,
                    env.channel,
                    env.method,
                    env.is_stream,
                )
                request = e2a_to_agent_request(env)

        _strip_untrusted_session_message_context(request)

        logger.info(
            "[AgentWebSocketServer] 收到请求: request_id=%s channel_id=%s is_stream=%s",
            request.request_id,
            request.channel_id,
            request.is_stream,
        )
        await self.dispatch_parsed_request(ws, request, send_lock)

    async def _handle_feishu_inbound(
        self,
        ws: Any,
        request: AgentRequest,
        send_lock: asyncio.Lock,
    ) -> None:
        """Resolve and persist a bound Feishu event without entering personal chat routing."""
        from jiuwenswarm.server.jiuwenmate.feishu_group_fanout import (
            FeishuInboundEvent,
            InboundDisposition,
        )

        disposition = InboundDisposition.REJECTED
        try:
            params = request.params if isinstance(request.params, dict) else {}
            event = FeishuInboundEvent.from_payload(params.get("event"))
            if not isinstance(event.expected_agent_id, str) or not event.expected_agent_id.strip():
                disposition = InboundDisposition.REJECTED
            else:
                fanout = await self._ensure_persistent_group_fanout()
                if fanout is not None:
                    disposition = await fanout.handle(event)
        except Exception as exc:
            logger.warning(
                "[AgentWebSocketServer] JM-08 inbound event rejected: error_type=%s",
                type(exc).__name__,
            )

        response = AgentResponse(
            request_id=request.request_id,
            channel_id=request.channel_id,
            ok=True,
            payload={"disposition": disposition.value},
            metadata=request.metadata,
        )
        wire = encode_agent_response_for_wire(response, response_id=request.request_id)
        async with send_lock:
            await send_wire_payload(ws, wire)

    async def _handle_dingtalk_inbound(
        self,
        ws: Any,
        request: AgentRequest,
        send_lock: asyncio.Lock,
    ) -> None:
        """Resolve and persist a bound DingTalk event without entering personal chat routing."""
        from jiuwenswarm.server.jiuwenmate.dingtalk_inbound import DingTalkInboundEvent
        from jiuwenswarm.server.jiuwenmate.feishu_group_fanout import InboundDisposition

        disposition = InboundDisposition.REJECTED
        try:
            params = request.params if isinstance(request.params, dict) else {}
            raw_event = params.get("event")
            lifecycle = isinstance(raw_event, dict) and raw_event.get("event_kind") == "group_lifecycle"
            if lifecycle:
                from jiuwenswarm.server.jiuwenmate.dingtalk_group_events import DingTalkGroupEvent

                event = DingTalkGroupEvent.from_payload(raw_event)
            else:
                event = DingTalkInboundEvent.from_payload(raw_event)
            if not isinstance(event.expected_agent_id, str) or not event.expected_agent_id.strip():
                disposition = InboundDisposition.REJECTED
            else:
                fanout = await self._ensure_persistent_group_fanout()
                if fanout is not None:
                    if lifecycle:
                        disposition = await fanout.dingtalk_inbound.handle_group_change(event)
                    else:
                        disposition = await fanout.dingtalk_inbound.handle(event)
        except Exception as exc:
            logger.warning(
                "[AgentWebSocketServer] JM-21 inbound event rejected: error_type=%s",
                type(exc).__name__,
            )

        response = AgentResponse(
            request_id=request.request_id,
            channel_id=request.channel_id,
            ok=True,
            payload={"disposition": disposition.value},
            metadata=request.metadata,
        )
        wire = encode_agent_response_for_wire(response, response_id=request.request_id)
        async with send_lock:
            await send_wire_payload(ws, wire)

    async def _handle_dingtalk_binding_check(
        self,
        ws: Any,
        request: AgentRequest,
        send_lock: asyncio.Lock,
    ) -> None:
        """Tell Gateway whether a colleague may serve a DingTalk app before that binding is saved."""
        from jiuwenswarm.server.jiuwenmate.execution_repository import ExecutionRepository
        from jiuwenswarm.server.jiuwenmate.service import default_data_dir

        params = request.params if isinstance(request.params, dict) else {}
        agent_id, app_id = params.get("agent_id"), params.get("app_id")
        ok, payload = False, {"error": "invalid DingTalk binding check"}
        if all(isinstance(value, str) and value.strip() for value in (agent_id, app_id)):
            try:
                repository = ExecutionRepository(default_data_dir() / "agents.sqlite3")
                served_elsewhere = await asyncio.to_thread(
                    repository.has_sessions_outside_dingtalk_app, "local", agent_id.strip(), app_id.strip(),
                )
                ok, payload = True, {"allowed": not served_elsewhere}
            except Exception as exc:  # noqa: BLE001 - an unknown answer must not approve the binding
                logger.warning(
                    "[AgentWebSocketServer] DingTalk binding check failed: error_type=%s", type(exc).__name__,
                )
                payload = {"error": "binding check unavailable"}
        response = AgentResponse(
            request_id=request.request_id,
            channel_id=request.channel_id,
            ok=ok,
            payload=payload,
            metadata=request.metadata,
        )
        wire = encode_agent_response_for_wire(response, response_id=request.request_id)
        async with send_lock:
            await send_wire_payload(ws, wire)

    async def _handle_jiuwenmate_connection_request(
        self,
        ws: Any,
        request: AgentRequest,
        send_lock: asyncio.Lock,
    ) -> None:
        """Answer Gateway's colleague connection requests, which it makes before changing channel bindings."""
        from jiuwenswarm.server.jiuwenmate.models import PersistentAgentError

        params = request.params if isinstance(request.params, dict) else {}
        adapter = self._jiuwenmate_web
        try:
            if request.req_method == ReqMethod.JIUWENMATE_CONNECTION_ATTACH:
                payload = await adapter.attach_connection(params)
            elif request.req_method == ReqMethod.JIUWENMATE_COLLEAGUE_CONNECTIONS:
                payload = await adapter.colleague_connections(params)
            else:
                payload = await adapter.remove_colleague(
                    params, im_runtime=getattr(self, "_feishu_agent_manager", None),
                )
            ok = True
        except PersistentAgentError as exc:
            ok, payload = False, {"error": str(exc), "code": exc.code}
        except Exception as exc:  # noqa: BLE001 - Gateway must not change bindings on an unknown answer
            logger.warning(
                "[AgentWebSocketServer] colleague connection request failed: error_type=%s", type(exc).__name__,
            )
            ok, payload = False, {"error": "colleague connection request failed", "code": "INTERNAL_ERROR"}
        response = AgentResponse(
            request_id=request.request_id,
            channel_id=request.channel_id,
            ok=ok,
            payload=payload,
            metadata=request.metadata,
        )
        wire = encode_agent_response_for_wire(response, response_id=request.request_id)
        async with send_lock:
            await send_wire_payload(ws, wire)

    async def _handle_welink_inbound(
        self,
        ws: Any,
        request: AgentRequest,
        send_lock: asyncio.Lock,
    ) -> None:
        """Accept one polled WeLink group message for the bound colleague."""
        from jiuwenswarm.server.jiuwenmate.feishu_group_fanout import InboundDisposition
        from jiuwenswarm.server.jiuwenmate.welink_inbound import (
            WelinkInboundEvent, welink_binding_for_agent,
        )

        disposition = InboundDisposition.RETRYABLE
        event = None
        try:
            params = request.params if isinstance(request.params, dict) else {}
            event = WelinkInboundEvent.from_payload(params.get("event"))
        except (TypeError, ValueError):
            disposition = InboundDisposition.REJECTED
        if event is not None:
            try:
                binding = welink_binding_for_agent(event.expected_agent_id)
                if binding is None or (binding.account, binding.assistant_credential_id) != (
                    event.account.strip(), event.assistant_credential_id.strip(),
                ):
                    disposition = InboundDisposition.REJECTED
                else:
                    fanout = await self._ensure_persistent_group_fanout()
                    if fanout is not None:
                        disposition = await fanout.accept_welink_message(event)
            except Exception as exc:
                logger.warning(
                    "[AgentWebSocketServer] WeLink inbound temporarily unavailable: error_type=%s",
                    type(exc).__name__,
                )

        response = AgentResponse(
            request_id=request.request_id,
            channel_id=request.channel_id,
            ok=True,
            payload={"disposition": disposition.value},
            metadata=request.metadata,
        )
        wire = encode_agent_response_for_wire(response, response_id=request.request_id)
        async with send_lock:
            await send_wire_payload(ws, wire)

    @staticmethod
    def _request_requires_sandbox_bootstrap(request: AgentRequest) -> bool:
        """Only configured internal Sandbox execution shares its startup barrier.

        A chat parameter cannot override the trusted server backend. Explicit
        internal mode may enable Sandbox at startup even when enabled is false;
        waiting preserves that existing Linux configuration contract.
        """
        if request.req_method == ReqMethod.COMMAND_SANDBOX:
            # Serialize config mutation with bootstrap, avoiding a late startup
            # enabling Sandbox after /sandbox disable returned successfully.
            return True
        if request.req_method not in {ReqMethod.CHAT_SEND, ReqMethod.CHAT_RESUME, ReqMethod.CHAT_ANSWER}:
            return False
        if not sys.platform.startswith("linux"):
            return False
        try:
            return (get_sandbox_startup_mode_explicit() == "internal"
                    and str(get_sandbox_endpoint().get("type") or "jiuwenbox").strip().lower() != "adx-environment")
        except Exception:  # noqa: BLE001 - an unknown backend retains its barrier
            return True

    async def dispatch_parsed_request(
        self, ws: Any, request: AgentRequest, send_lock: asyncio.Lock
    ) -> None:
        """Dispatch an already-parsed request. Used by Front after CONTROL_READY."""
        if request.req_method == ReqMethod.TTS_SYNTHESIZE:
            # The Gateway's voice extension owns synthesis. A missing handler
            # can forward this call, but it must never start a chat turn.
            wire = self._send_error_response(
                ws, request, send_lock, "Text-to-speech is unavailable.", "METHOD_NOT_FOUND",
            )
            async with send_lock:
                await send_wire_payload(ws, wire)
            return
        if request.req_method == ReqMethod.JIUWENMATE_CHANNEL_CONFIG_SYNC:
            params = request.params if isinstance(request.params, dict) else {}
            channels = params.get("channels")
            try:
                from jiuwenswarm.common.config import apply_channel_config_snapshot

                applied = await asyncio.to_thread(apply_channel_config_snapshot, channels)
                if applied:
                    ok, payload = True, {"applied": True}
                else:
                    ok, payload = False, {
                        "applied": False,
                        "error": "channel snapshot was not applied",
                        "code": "BAD_REQUEST",
                    }
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "[AgentServer] channel config sync failed: %s",
                    type(exc).__name__,
                )
                ok, payload = False, {
                    "applied": False,
                    "error": "channel config sync failed",
                    "code": "INTERNAL_ERROR",
                }
            response = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=ok,
                payload=payload,
                metadata=request.metadata,
            )
            async with send_lock:
                await send_wire_payload(
                    ws, encode_agent_response_for_wire(response, response_id=request.request_id)
                )
            return
        if request.req_method == ReqMethod.JIUWENMATE_FEISHU_PREPARE:
            params = request.params if isinstance(request.params, dict) else {}
            agent_id = params.get("agent_id")
            payload = {"status": "unavailable"}
            if isinstance(agent_id, str) and agent_id.strip() and set(params) == {"agent_id"}:
                manager = getattr(self, "_feishu_agent_manager", None)
                if manager is not None:
                    payload = manager.schedule_feishu_cli("local", agent_id)
                else:
                    payload = await self._jiuwenmate_web.prepare_feishu_cli(agent_id)
            response = AgentResponse(request_id=request.request_id, channel_id=request.channel_id,
                                     ok=True, payload=payload, metadata=request.metadata)
            async with send_lock:
                await send_wire_payload(ws, encode_agent_response_for_wire(response, response_id=request.request_id))
            return
        if request.req_method == ReqMethod.JIUWENMATE_GROUP_RESPONSE:
            await self._handle_feishu_group_response(ws, request, send_lock)
            return
        if request.req_method == ReqMethod.JIUWENMATE_DELIVERY_ACK:
            await self._handle_result_delivery_ack(ws, request, send_lock)
            return
        if request.req_method == ReqMethod.JIUWENMATE_THINKING_NOTICE_ACK:
            await self._handle_thinking_notice_ack(ws, request, send_lock)
            return
        if request.req_method == ReqMethod.JIUWENMATE_DINGTALK_INBOUND:
            await self._handle_dingtalk_inbound(ws, request, send_lock)
            return
        if request.req_method in (
            ReqMethod.JIUWENMATE_CONNECTION_ATTACH,
            ReqMethod.JIUWENMATE_COLLEAGUE_CONNECTIONS,
            ReqMethod.JIUWENMATE_COLLEAGUE_REMOVE,
        ):
            await self._handle_jiuwenmate_connection_request(ws, request, send_lock)
            return
        if request.req_method == ReqMethod.JIUWENMATE_FEISHU_INBOUND:
            await self._handle_feishu_inbound(ws, request, send_lock)
            return
        if request.req_method == ReqMethod.JIUWENMATE_WELINK_INBOUND:
            await self._handle_welink_inbound(ws, request, send_lock)
            return
        if request.req_method == ReqMethod.CHAT_SEND:
            evaluation_input = is_single_use_evaluation((request.params or {}).get("mode"))
            server_logger.info(
                "[AgentServer] chat input received: request_id=%s session_id=%s channel_id=%s query=%s",
                request.request_id,
                request.session_id,
                request.channel_id,
                "<evaluation>" if evaluation_input else preview_text(_request_query_text(request)),
            )

        pending_chat_request: tuple[AgentRuntime, str, str] | None = None
        registry = getattr(self, "_preparation_registry", None)
        priority_token = None
        if (registry is not None and not getattr(self, "_execution_minimum_observed", False)
                and should_trigger_before_chat_request(request)):
            priority_token = registry.pause_background()
            tokens = getattr(self, "_startup_preparation_tokens", None)
            if tokens is None:
                tokens = self._startup_preparation_tokens = set()
            tokens.add(priority_token)
        # 请求级 ext 抬升（X-User-Token 等）：把本请求 metadata['ext'] 抬到
        # ContextVar，供本轮栈内消费（如 MCP 动态 token 网关的每请求用户授权
        # 覆盖，见 mcp_dynamic_token_patch）。无 ext 的请求 lift 返回 None，
        # finally 里 reset 为 no-op。
        ext_token = lift_from_metadata(request.metadata)
        # 企业版执行面（归档/删除、session.rename、team.bind、lifecycle.guard、
        # Gateway adapter 等）都会经 get_agent_sessions_dir / agent_root 读盘；
        # Front 控制面已用 bind_control_tenant，此处对齐，避免落到 default 三元组。
        from jiuwenswarm.enterprise.tenant.tenant_identity import bind_control_tenant

        _tenant_cm = bind_control_tenant(request)
        _tenant_cm.__enter__()
        try:
            if self._request_requires_sandbox_bootstrap(request):
                preparation = getattr(self, "_sandbox_start_task", None)
                if preparation is not None:
                    from jiuwenswarm.server.worker.preparation import (
                        CapabilityUnavailableError,
                    )

                    try:
                        if registry is not None:
                            await registry.ensure("sandbox")
                        else:
                            await asyncio.shield(preparation)
                    except CapabilityUnavailableError:
                        # Startup was already best-effort. Keep explicit
                        # /sandbox enable retry and the existing backend/error
                        # resolution available after a failed warm pass.
                        logger.warning("[AgentServer] Sandbox bootstrap unavailable")
            from jiuwenswarm.server.runtime.group_requests import dispatch_group_request

            if await dispatch_group_request(self, ws, request, send_lock):
                return
            if request.req_method is not None and request.req_method.value.startswith("assets.publish."):
                await self._handle_asset_publish(ws, request, send_lock)
                return
            if request.req_method in CLIENT_ATTACH_REQ_METHODS:
                await handle_client_attach_request(ws, request, send_lock, self.send_push)
                return
            if request.req_method in _PERSONAL_CONTEXT_REQ_METHODS:
                preparation = getattr(self, "_personal_context_start_task", None)
                if preparation is not None:
                    if registry is not None:
                        await registry.ensure("personal_context")
                    else:
                        await asyncio.shield(preparation)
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

            if request.channel_id == "acp" and request.req_method != ReqMethod.INITIALIZE:
                metadata = dict(request.metadata or {})
                ws_caps = self._get_ws_acp_client_capabilities(ws)
                metadata.setdefault(
                    "acp_client_capabilities",
                    ws_caps or self._agent_manager.get_client_capabilities("acp"),
                )
                request.metadata = metadata

            if await self._handle_gateway_cron_callback(ws, request, send_lock):
                return

            if await self._handle_lifecycle_request(ws, request, send_lock):
                return
            # A4P configuration belongs to the application. A legacy client
            # may still provide a session ID, even for an archived session.
            if request.req_method in {ReqMethod.A4P_CONFIG_GET, ReqMethod.A4P_CONFIG_UPDATE}:
                await self._handle_a4p_request(ws, request, send_lock)
                return
            from jiuwenswarm.server.runtime.session.lifecycle import (
                LifecycleError,
                guard,
            )
            guarded_params = request.params if isinstance(request.params, dict) else {}
            guarded_method = request.req_method.value if request.req_method else ""
            unguarded_methods = {
                "session.list", "project.list", "project.info", "project.get_sessions",
                "project.get_cron_sessions", "project.pinned_sessions", "chat.cancel",
                "session.stop", "voice.task.checkpoint.ack", "recommendation.job",
                # A released view only cleans up its existing association;
                # its exact identity is checked even if the Session archived.
                "session.detach",
            }
            # 仅广场/目录只读 RPC 跳过会话存活校验（#5886）。不要复用
            # _is_stateless_method_request：其前缀含 skills.toggle / rebuild 等写操作。
            if (
                guarded_method not in unguarded_methods
                and not self._skips_session_lifecycle_guard(request)
            ):
                try:
                    guard(
                        str(guarded_params.get("session_id") or request.session_id or ""),
                        str(guarded_params.get("project_id") or ""),
                    )
                except LifecycleError as exc:
                    resp = AgentResponse(request_id=request.request_id, channel_id=request.channel_id, ok=False,
                                         payload={"code": exc.code, "error": str(exc)}, metadata=request.metadata)
                    async with send_lock:
                        await send_wire_payload(
                            ws, encode_agent_response_for_wire(resp, response_id=request.request_id)
                        )
                    return

            if await self._dispatch_gateway_adapter_request(ws, request, send_lock):
                return

            if request.req_method in {
                ReqMethod.CHAT_SEND, ReqMethod.CHAT_RESUME, ReqMethod.CHAT_ANSWER,
            } and request.session_id:
                runtime = self._execution_runtime()
                runtime.begin_chat_request(request.session_id, request.request_id)
                pending_chat_request = (runtime, request.session_id, request.request_id)

            # Extensions must observe and may normalize chat input before
            # automatic team binding or any other request-side effect. Runtime
            # execution below is told not to trigger this hook a second time.
            await self._trigger_before_chat_request_hook(request)

            if request.req_method == ReqMethod.HEARTBEAT_JOB:
                await self._handle_heartbeat_job(ws, request, send_lock)
                return

            if request.req_method == ReqMethod.SESSION_LIST:
                await self._handle_session_list(ws, request, send_lock)
                return
            if request.req_method == ReqMethod.SESSION_RENAME:
                await self._handle_session_rename(ws, request, send_lock)
                return
            if request.req_method == ReqMethod.SESSION_REBIND_PROJECT:
                await self._handle_session_rebind_project(ws, request, send_lock)
                return
            if request.req_method == ReqMethod.SESSION_SWITCH:
                await self._handle_session_switch(ws, request, send_lock)
                return
            if request.req_method in {ReqMethod.SESSION_PERMISSION_SET, ReqMethod.SESSION_PERMISSION_GET}:
                await self._handle_session_permission(ws, request, send_lock)
                return
            if request.req_method == ReqMethod.MODE_SET:
                await self._handle_mode_set(ws, request, send_lock)
                return
            if request.req_method == ReqMethod.MODE_GET:
                await self._handle_mode_get(ws, request, send_lock)
                return
            if request.req_method == ReqMethod.SESSION_DETACH:
                await self._handle_session_detach(ws, request, send_lock)
                return
            if request.req_method == ReqMethod.SESSION_PLAN_STATUS:
                await self._handle_session_plan_status(ws, request, send_lock)
                return
            if request.req_method == ReqMethod.SESSION_INPUT_INTENT:
                await self._handle_session_input_intent(ws, request, send_lock)
                return
            if request.req_method == ReqMethod.RECOMMENDATION:
                await self._handle_recommendation(ws, request, send_lock)
                return
            if request.req_method == ReqMethod.PROMPT_SUGGESTION_CANCEL:
                from jiuwenswarm.agents.harness.common.recommendation.prompt_suggestion import (
                    forks,
                )

                session_id = str(request.session_id or "").strip()
                try:
                    cancelled = forks.cancel_suggestion(session_id) if session_id else False
                except Exception:  # noqa: BLE001 - a failed cancel still owns the client an answer
                    logger.warning(
                        "[AgentWebSocketServer] cancel suggestion failed: session_id=%s",
                        session_id,
                        exc_info=True,
                    )
                    cancelled = False
                response = AgentResponse(
                    request_id=request.request_id, channel_id=request.channel_id,
                    ok=bool(session_id),
                    payload=({"cancelled": cancelled} if session_id
                             else {"error": "session_id is required", "code": "BAD_REQUEST"}),
                    metadata=request.metadata,
                )
                async with send_lock:
                    wire_payload = encode_agent_response_for_wire(
                        response, response_id=request.request_id
                    )
                    await send_wire_payload(ws, wire_payload)
                return
            if request.req_method == ReqMethod.SESSION_MESSAGE_CONTINUE_QUEUED:
                await self._handle_session_message_continue_queued(ws, request, send_lock)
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
            if request.req_method in get_a4p_req_methods():
                await self._handle_a4p_request(ws, request, send_lock)
                return
            if request.req_method == ReqMethod.HISTORY_GET:
                if request.is_stream:
                    await self._handle_history_get_stream(ws, request, send_lock)
                else:
                    await self._handle_history_get(ws, request, send_lock)
                return
            if request.req_method == ReqMethod.HISTORY_APPEND_RECORD:
                await self._handle_history_append_record(ws, request, send_lock)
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
            if request.req_method == ReqMethod.PROACTIVE_FEEDBACK:
                await self._handle_proactive_feedback(ws, request, send_lock)
                return
            if request.req_method == ReqMethod.COMMAND_WORKFLOWS:
                await self._handle_command_workflows(ws, request, send_lock)
                return
            if request.req_method == ReqMethod.SWARMFLOW_PAUSE:
                await self._handle_swarmflow_pause(ws, request, send_lock)
                return
            if request.req_method == ReqMethod.SWARMFLOW_RESUME:
                await self._handle_swarmflow_resume(ws, request, send_lock)
                return
            if request.req_method == ReqMethod.SWARMFLOW_STOP:
                await self._handle_swarmflow_stop(ws, request, send_lock)
                return
            if request.req_method == ReqMethod.TEAM_HISTORY_GET:
                await self._handle_team_history_get(ws, request, send_lock)
                return
            if request.req_method == ReqMethod.TEAM_MEMBERS_GET:
                await self._handle_team_members_get(ws, request, send_lock)
                return
            if request.req_method == ReqMethod.TEAM_LIST:
                await self._handle_team_list(ws, request, send_lock)
                return
            if request.req_method == ReqMethod.ORG_SNAPSHOT:
                await self._handle_org_snapshot(ws, request, send_lock)
                return
            if request.req_method == ReqMethod.ORG_EXPERT_TEAMS_ADD:
                from jiuwenswarm.server.context import build_ws_request_context
                from jiuwenswarm.server.dispatch import try_dispatch

                await try_dispatch(build_ws_request_context(self, ws, request, send_lock))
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
            if request.req_method == ReqMethod.MCP_LIST:
                await self._handle_mcp_list(ws, request, send_lock)
                return
            if request.req_method == ReqMethod.MCP_SHOW:
                await self._handle_mcp_show(ws, request, send_lock)
                return
            if request.req_method == ReqMethod.MCP_INSTALL:
                await self._handle_mcp_install(ws, request, send_lock)
                return
            if request.req_method == ReqMethod.MCP_UNINSTALL:
                await self._handle_mcp_uninstall(ws, request, send_lock)
                return
            if request.req_method == ReqMethod.MCP_CONNECT:
                await self._handle_mcp_connect(ws, request, send_lock)
                return
            if request.req_method == ReqMethod.MCP_WAIT_AUTH:
                await self._handle_mcp_wait_auth(ws, request, send_lock)
                return
            if request.req_method == ReqMethod.MCP_OAUTH_START:
                await self._handle_mcp_oauth_start(ws, request, send_lock)
                return
            if request.req_method == ReqMethod.MCP_CANCEL_CONNECT:
                await self._handle_mcp_cancel_connect(ws, request, send_lock)
                return
            if request.req_method == ReqMethod.MCP_DISCONNECT:
                await self._handle_mcp_disconnect(ws, request, send_lock)
                return
            if request.req_method == ReqMethod.MCP_REGISTER_CUSTOM:
                await self._handle_mcp_register_custom(ws, request, send_lock)
                return
            if request.req_method == ReqMethod.MCP_DELETE_CUSTOM:
                await self._handle_mcp_delete_custom(ws, request, send_lock)
                return
            if request.req_method == ReqMethod.MCP_SAVE_CREDENTIALS:
                await self._handle_mcp_save_credentials(ws, request, send_lock)
                return
            if request.req_method == ReqMethod.MCP_RESCAN:
                await self._handle_mcp_rescan(ws, request, send_lock)
                return
            if request.req_method in (
                ReqMethod.MCP_APP_LIST_TOOLS,
                ReqMethod.MCP_APP_READ_RESOURCE,
                ReqMethod.MCP_APP_CALL_TOOL,
            ):
                await self._handle_mcp_app(ws, request, send_lock)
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
            if request.req_method == ReqMethod.AUTH_CREDENTIALS_UPDATE:
                await self._handle_auth_credentials_update(ws, request, send_lock)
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
            # Trajectory diagnosis: run, query and TTSE writes proxied by the Gateway.
            if request.req_method in _DIAGNOSIS_REQ_METHODS:
                await self._handle_diagnosis_request(ws, request, send_lock)
                return
            if request.req_method in _TRAJECTORY_REQ_METHODS:
                await self._handle_trajectory_request(ws, request, send_lock)
                return
            # RSI 优化平台：16 个 rsi.* web method 统一分发（B2）
            if (
                isinstance(request.req_method, ReqMethod)
                and request.req_method.value.startswith("rsi.")
            ):
                await self._handle_rsi_request(ws, request, send_lock)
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
                request, intent = normalized_intent_request(request)
                params = request.params if isinstance(request.params, dict) else {}
                # 断连合成请求不是用户输入的 intent，跳过契约校验，确保连接断开后
                # cleanup_client_disconnect_session_runtime 仍能执行清理。
                if not self._is_client_disconnect_cancel_request(request):
                    # 契约校验前置（早退分支也覆盖）：未知 intent 直接回错误应答、
                    # 不做任何会话/任务操作。
                    intent_error = unknown_interrupt_intent_error(intent)
                    if intent_error:
                        logger.error(
                            "[AgentWebSocketServer] cancel: 拒绝未知 intent（未做任何会话操作）: session_id=%s intent=%s",
                            request.session_id or "default",
                            intent,
                        )
                        response = AgentResponse(
                            request_id=request.request_id, channel_id=request.channel_id,
                            ok=False,
                            payload=reject_interrupt_result_payload(intent, intent_error),
                        )
                        async with send_lock:
                            await send_wire_payload(
                                ws, encode_agent_response_for_wire(response, response_id=request.request_id)
                            )
                        return
                # Runtime owns exact execution cancellation for a
                # target_request_id. Do not first terminate every response
                # stream in the Session bucket.
                owner_stop = params.get("organization_owner_stop") is True or params.get("organization_stop") is True
                if (
                    params.get("target_request_id")
                    or owner_stop
                    or self._is_targeted_expert_cancel_request(request)
                ):
                    await self._handle_cancel(ws, request, send_lock)
                    return
                if isinstance(request.params, dict) and request.params.get("wait_for_stop"):
                    try:
                        await self._execution_runtime().stop_session_for_archive(
                            channel_id=request.channel_id or "default",
                            session_id=request.session_id or "default",
                        )
                        response = AgentResponse(
                            request_id=request.request_id, channel_id=request.channel_id,
                            ok=True, payload={"success": True},
                        )
                    except Exception as exc:
                        response = AgentResponse(
                            request_id=request.request_id, channel_id=request.channel_id,
                            ok=False, payload={"success": False, "error": str(exc)},
                        )
                    async with send_lock:
                        await send_wire_payload(
                            ws, encode_agent_response_for_wire(response, response_id=request.request_id)
                        )
                    return
                # 中断请求：根据 intent 决定是否取消流式任务
                sid = request.session_id or "default"
                cleanup_after_cancel = self._is_client_disconnect_cancel_request(request)

                # 只有 cancel/supplement 才取消流式任务
                # pause/resume 不取消，因为任务仍在运行（pause 在 checkpoint 阻塞，resume 解除阻塞）
                stream_tasks: list[asyncio.Task] = []
                if intent in ("cancel", "supplement"):
                    entries = self._session_stream_tasks.get(sid, {})
                    for stream_task, stream_stop_event in list(entries.items()):
                        if stream_task.done():
                            continue
                        logger.info(
                            "[AgentWebSocketServer] cancel: 终止 session 流式任务: session_id=%s intent=%s",
                            sid,
                            intent,
                        )
                        stream_stop_event.set()
                        stream_task.cancel()
                        stream_tasks.append(stream_task)

                cancel_response: AgentResponse | None = None
                try:
                    # 专门处理 cancel，复用已有 agent（不再 fallthrough 到 _handle_unary）
                    # allow_create=False：找不到已有 agent 时不 fallback 新建（见 _handle_cancel docstring）。
                    cancel_response = await self._handle_cancel(
                        ws,
                        request,
                        send_lock,
                        allow_create=False,
                        send_response=not cleanup_after_cancel,
                    )
                finally:
                    if stream_tasks:
                        results = await asyncio.gather(*stream_tasks, return_exceptions=True)
                        for result in results:
                            if isinstance(result, Exception) and not isinstance(result, asyncio.CancelledError):
                                logger.warning(
                                    "[AgentWebSocketServer] cancel: stream task cleanup failed: "
                                    "session_id=%s intent=%s error=%s",
                                    sid,
                                    intent,
                                    result,
                                )
                    if cleanup_after_cancel and intent in ("cancel", "supplement"):
                        cleanup_succeeded = (
                            await self._cleanup_client_disconnect_session_runtime(
                                request
                            )
                        )
                        if cancel_response is not None:
                            if not cleanup_succeeded:
                                cancel_response.ok = False
                                cancel_response.payload = {
                                    "event_type": "chat.interrupt_result",
                                    "success": False,
                                    "error": "session runtime cleanup failed",
                                }
                            wire = encode_agent_response_for_wire(
                                cancel_response,
                                response_id=request.request_id,
                            )
                            async with send_lock:
                                await send_wire_payload(ws, wire)
                return
            await self._ensure_auto_team_binding_for_chat(request)
            if request.is_stream:
                await self._handle_stream(ws, request, send_lock)
            else:
                await self._handle_unary(ws, request, send_lock)
        except asyncio.CancelledError:
            # 流式任务被 interrupt 取消，正常退出无需报错
            logger.info(
                "[AgentWebSocketServer] 任务被取消: request_id=%s session_id=%s",
                request.request_id,
                request.session_id,
            )
        except WebSocketConnectionClosed as e:
            logger.info(
                "[AgentWebSocketServer] WebSocket 已关闭，放弃请求回包: %s",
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
        except ClientToolAnswerMismatch as e:
            logger.info(
                "[AgentWebSocketServer] client tool results refused: request_id=%s: %s",
                request.request_id,
                e,
            )
            wire = AgentWebSocketServer._send_error_response(ws, request, send_lock, str(e), e.code)
            async with send_lock:
                await send_wire_payload(ws, wire)
        except Exception as e:
            if self._is_expired_web_permission_answer(request, e):
                await self._send_runtime_event(
                    ws, RuntimeEvent(
                        request_id=request.request_id, channel_id=request.channel_id,
                        session_id=request.session_id, payload=expired_permission_card_payload(),
                        is_complete=True, ok=False,
                    ), send_lock, streaming=True, sequence=0,
                )
                return
            logger.exception(
                "[AgentWebSocketServer] 处理请求失败: request_id=%s: %s",
                request.request_id,
                e,
            )
            wire = AgentWebSocketServer._send_error_response(
                ws,
                request,
                send_lock,
                str(e),
                (
                    getattr(e, "code", None)
                    if isinstance(getattr(e, "code", None), str)
                    and getattr(e, "code", None).startswith("AGENT_GROUP_")
                    else None
                ),
            )
            async with send_lock:
                await send_wire_payload(ws, wire)
        except BaseException as e:
            # Last-resort net for BaseExceptionGroup escapes. A
            # BaseExceptionGroup is only an Exception subclass when *every*
            # sub-exception is, so one containing GeneratorExit/CancelledError
            # (from anyio task-group teardown — the MCP SDK's streamable/
            # SSE clients, but also openjiuwen's runner/manager task groups
            # on cooperative cancellation) sails through ``except Exception``
            # above. Per-call coercion lives in the MCP module
            # (call_timeout_patch / tools fetch); this top-level net catches
            # anything that slips past those, coerces it to an Exception,
            # and sends a failure response so the frontend doesn't hang on a
            # missing res. KeyboardInterrupt and bare CancelledError
            # (cooperative cancellation, e.g. ws disconnect) are re-raised
            # verbatim by reraise_as_exception so they propagate as signals.
            from jiuwenswarm.server.runtime.mcp.exc_group import (
                reraise_as_exception,
            )
            try:
                reraise_as_exception(e)
            except KeyboardInterrupt:
                logger.exception(
                    "[AgentWebSocketServer] 处理请求失败(KeyboardInterrupt): request_id=%s",
                    request.request_id
                )
                raise
            except Exception as coerced:
                logger.exception(
                    "[AgentWebSocketServer] 处理请求失败(BaseException 逃逸): request_id=%s: %s",
                    request.request_id,
                    coerced,
                )
                wire = AgentWebSocketServer._send_error_response(
                    ws, request, send_lock, str(coerced),
                )
                async with send_lock:
                    await send_wire_payload(ws, wire)
        finally:
            reset_ext(ext_token)
            if priority_token is not None:
                registry.resume_background(priority_token)
                self._startup_preparation_tokens.discard(priority_token)
            if pending_chat_request is not None:
                runtime, session_id, request_id = pending_chat_request
                runtime.end_chat_request(session_id, request_id)
            _tenant_cm.__exit__(None, None, None)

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
            cleaned = await self._execution_runtime().cleanup_session(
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

    # Public alias for ServerContext (G.CLS.11).
    cleanup_client_disconnect_session_runtime = _cleanup_client_disconnect_session_runtime

    async def _trigger_before_chat_request_hook(self, request: AgentRequest) -> None:
        await trigger_before_chat_request(request)

    async def _handle_cancel(
        self,
        ws: Any,
        request: AgentRequest,
        send_lock: asyncio.Lock,
        *,
        allow_create: bool = False,
        send_response: bool = True,
    ) -> AgentResponse:
        """Cancel through the transport-independent Runtime operation.

        定向判定统一走 ``_is_targeted_expert_cancel_request``（owner 未知时也判为定向）。
        这里若沿用严格版 ``_is_targeted_expert_request`` 重判，owner 未知的取消会在本函数里
        翻成 False、掉进会话级取消，把 owner 团队正在跑的 turn 一起取消——与
        ``_cancel_targeted_expert`` 的 "never the owner turn" 相悖。
        """
        params = request.params if isinstance(request.params, dict) else {}
        session_cancel = params.get("intent", "cancel") == "cancel" and bool(request.session_id)
        if session_cancel:
            # Colleague cancellation is additive: it must never block the existing
            # expert / organization stop below, and groups without colleagues skip it.
            try:
                from jiuwenswarm.server.runtime.group_service import read_group

                group = read_group(request.session_id)
                if group is not None and any(item.get("kind") == "colleague" for item in group.get("members", [])):
                    await self._jiuwenmate_web.stop_swarmchat_group(
                        request.session_id, user_id=str(getattr(request, "user_id", "") or ""),
                        channel_id=request.channel_id or "default",
                    )
            except Exception:
                logger.warning(
                    "[AgentWebSocketServer] SwarmChat colleague stop failed; continuing group cancel: session=%s",
                    request.session_id, exc_info=True,
                )
        organization_stop = params.get("organization_owner_stop") is True or params.get("organization_stop") is True
        targeted_stop = not organization_stop and self._is_targeted_expert_cancel_request(request)
        scoped_stop = organization_stop or targeted_stop or bool(str(params.get("target_request_id") or "").strip())
        if session_cancel and not scoped_stop and not self._is_client_disconnect_cancel_request(request):
            # Also additive: a whole-group stop withdraws judgements and notifications nobody consumed yet.
            try:
                from jiuwenswarm.server.runtime import group_auto_reply
                from jiuwenswarm.server.runtime.group_service import read_group

                group = read_group(request.session_id)
                if group is not None:
                    await group_auto_reply.stop(group)
            except Exception:
                logger.warning(
                    "[AgentWebSocketServer] Group auto-reply stop failed; continuing group cancel: session=%s",
                    request.session_id, exc_info=True,
                )
        if organization_stop:
            resp = await self._cancel_organization(request)
        elif targeted_stop:
            resp = await self._cancel_targeted_expert(request)
        else:
            from jiuwenswarm.server.runtime.organization_execution import owner_is_stopped, set_owner_stopped

            resume_owner = params.get("intent") in {"resume", "supplement"} and owner_is_stopped(request.session_id)
            if resume_owner:
                from jiuwenswarm.server.runtime.organization_owner_inbox import owner_inbox

                owner_id = str((get_session_metadata(request.session_id) or {}).get("team_name") or "")
                store = owner_inbox()
                if await asyncio.to_thread(store.enabled_at, request.session_id, owner_id) is None:
                    await asyncio.to_thread(store.enable, request.session_id, owner_id, 0.0)
                set_owner_stopped(request.session_id, False)
            try:
                resp = await self._execution_runtime().cancel_request(request, allow_create=allow_create)
            except (Exception, asyncio.CancelledError):
                if resume_owner:
                    set_owner_stopped(request.session_id, True)
                raise
            if resume_owner and (not resp.ok or (resp.payload or {}).get("success") is False):
                set_owner_stopped(request.session_id, True)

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
        return PlanModeController.should_sync(request)

    @staticmethod
    def _is_explicit_plan_entry_request(request: AgentRequest) -> bool:
        return PlanModeController.is_explicit_entry(request)

    @staticmethod
    def _session_mode_sync_lock(session_id: str) -> asyncio.Lock:
        return _SERVER_PLAN_CONTROLLER.lock_for(session_id)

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
        controller = self._execution_runtime().plan_controller
        for payload in await controller.check_post_process_exit(request, agent):
            await self._push_plan_mode_exited(
                request,
                exit_mode=str(payload.get("mode") or ""),
            )

    @staticmethod
    def _is_stateless_method_request(request: AgentRequest) -> bool:
        """Return True for RPCs that skip session adapter setup."""
        return is_stateless_method_request(request)

    # Skill plaza / catalog reads that must work even when the chat session
    # attached by the UI has been permanently deleted (#5886). Write RPCs such
    # as skills.toggle / skills.rebuild keep going through lifecycle.guard.
    _SESSION_LIFECYCLE_GUARD_SKIP_METHODS = frozenset({
        "skills.list",
        "plugins.list",
    })
    _SESSION_LIFECYCLE_GUARD_SKIP_PREFIXES = (
        "skills.swarmskillshub.",
        "skills.online_search.",
    )

    @classmethod
    def _skips_session_lifecycle_guard(cls, request: AgentRequest) -> bool:
        """Return True when the RPC must not be blocked by a deleted session.

        Narrower than ``_is_stateless_method_request``: that predicate only
        means "skip adapter rebuild", and includes write methods under
        ``skills.*`` / ``plugins.*``. This one is the session-lifecycle
        bypass for plaza/catalog reads only.
        """
        if request.req_method is None:
            return False
        method = request.req_method.value
        if method in cls._SESSION_LIFECYCLE_GUARD_SKIP_METHODS:
            return True
        return method.startswith(cls._SESSION_LIFECYCLE_GUARD_SKIP_PREFIXES)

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
        """Compatibility wrapper around transport-independent Runtime setup."""
        return await prepare_chat_turn(
            self._agent_manager,
            request,
            channel_id,
            sync_metadata=sync_metadata,
            metadata_sync=_sync_chat_request_metadata,
        )

    @staticmethod
    def _session_may_hold_plan_state(request: AgentRequest, session_id: str) -> bool:
        return _SERVER_PLAN_CONTROLLER.may_hold_state(request, session_id)

    async def _handle_session_plan_status(
        self,
        ws: Any,
        request: AgentRequest,
        send_lock: asyncio.Lock,
    ) -> None:
        """``session.plan_status``：只读查询当前会话是否处于计划模式。

        不调用 ``switch_mode`` / ``ensure_live_session_instance``，也不改
        ``_plan_active_sessions``。单 agent 有 live session 时以 ``plan_mode``
        为准（能纠正 metadata 仍是 ``*.plan``、agent 已退出的情况）；否则回退
        metadata.mode。集群的 plan 写在 metadata / team runtime，不走
        DeepAgent ``plan_mode``——同 session 上常有为 Goal 等 RPC 拉起的
        DeepAdapter，默认 ``plan_mode=normal``，若当成权威会把
        ``team.work.plan`` 误判成未在计划里。
        """
        params = request.params if isinstance(request.params, dict) else {}
        sid = str(params.get("session_id") or request.session_id or "").strip()
        if not sid:
            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=False,
                payload={"error": "session_id is required", "code": "BAD_REQUEST"},
                metadata=request.metadata,
            )
        else:
            meta = get_session_metadata(
                sid,
                cache_bust=True,
                enable_writeback=False,
            )
            if not meta:
                resp = AgentResponse(
                    request_id=request.request_id,
                    channel_id=request.channel_id,
                    ok=False,
                    payload={"error": "session not found", "code": "NOT_FOUND"},
                    metadata=request.metadata,
                )
            else:
                metadata_mode = meta.get("mode")
                live_plan_mode = (
                    None
                    if is_team_mode(metadata_mode)
                    else self._try_read_live_plan_mode(sid)
                )
                in_plan = self._combine_session_in_plan(
                    live_plan_mode=live_plan_mode,
                    session_id=sid,
                    metadata_mode=metadata_mode,
                )
                resp = AgentResponse(
                    request_id=request.request_id,
                    channel_id=request.channel_id,
                    ok=True,
                    payload={"session_id": sid, "in_plan": in_plan},
                    metadata=request.metadata,
                )
        if getattr(resp, "agent_ref", None) is None:
            resp.agent_ref = request.agent_ref
        wire = encode_agent_response_for_wire(resp, response_id=request.request_id)
        async with send_lock:
            await send_wire_payload(ws, wire)

    @staticmethod
    def _combine_session_in_plan(
        *,
        live_plan_mode: str | None,
        session_id: str,
        metadata_mode: Any,
    ) -> bool:
        """Combine live agent plan_mode, in-process marker, and metadata.mode.

        Team sessions ignore live DeepAgent ``plan_mode``: cluster plan is
        persisted on ``metadata.mode`` (``team.*.plan``), while a live
        DeepAdapter on the same session_id typically still has the default
        ``normal`` plan_mode and would falsely report not-in-plan.
        """
        if is_team_mode(metadata_mode):
            if session_id in _plan_active_sessions:
                return True
            return is_plan_mode(metadata_mode)
        if isinstance(live_plan_mode, str) and live_plan_mode.strip():
            return live_plan_mode.strip() == "plan"
        if session_id in _plan_active_sessions:
            return True
        return is_plan_mode(metadata_mode)

    def _try_read_live_plan_mode(self, session_id: str) -> str | None:
        """Read ``plan_mode.mode`` from a live DeepAgent, if one is already running.

        Does not start a session or build an adapter. Missing live state is
        not an error: the caller falls back to metadata.
        """
        from jiuwenswarm.agents.harness.common.session_ops_service import (
            resolve_live_agent_session,
        )

        agents_by_channel = getattr(self._agent_manager, "agents", None) or {}
        if not isinstance(agents_by_channel, dict):
            return None
        for channel_agents in agents_by_channel.values():
            if not isinstance(channel_agents, dict):
                continue
            for agent in channel_agents.values():
                getter = getattr(agent, "get_live_session_instance", None)
                if not callable(getter):
                    continue
                try:
                    deep_agent = getter(session_id)
                    if deep_agent is None:
                        continue
                    session = resolve_live_agent_session(deep_agent, session_id)
                    if session is None:
                        continue
                    load_state = getattr(deep_agent, "load_state", None)
                    if not callable(load_state):
                        continue
                    state = load_state(session)
                    mode = getattr(getattr(state, "plan_mode", None), "mode", None)
                except Exception as exc:
                    logger.warning(
                        "[session.plan_status] skip live agent while reading "
                        "plan_mode: session=%s error=%s",
                        session_id,
                        exc,
                    )
                    continue
                if isinstance(mode, str) and mode.strip():
                    return mode.strip()
        return None

    @staticmethod
    async def _open_plan_state_session(
        agent: Any,
        session_id: str | None,
    ) -> tuple[Any, Any, bool]:
        return await PlanModeController.open_state_session(agent, session_id)

    async def _ensure_code_mode_state(
        self,
        request: AgentRequest,
        mode: str,
        sub_mode: str,
        agent: Any,
    ) -> bool:
        controller = self._execution_runtime().plan_controller
        result = await controller.ensure_state(request, mode, sub_mode, agent)
        if not result.restored:
            for payload in result.events:
                await self._push_plan_mode_exited(
                    request,
                    exit_mode=str(payload.get("mode") or ""),
                )
        return result.restored

    async def _handle_unary(
        self, ws: Any, request: AgentRequest, send_lock: asyncio.Lock
    ) -> None:
        await self._handle_unary_impl(ws, request, send_lock)

    async def _handle_unary_impl(
        self, ws: Any, request: AgentRequest, send_lock: asyncio.Lock
    ) -> None:
        """非流式处理：调用 process_message，返回一条 E2AResponse 线 JSON。"""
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

        runtime = self._execution_runtime()
        resume_state = await self._open_session_message_resume(request)
        resume_outcome = "unknown"
        resume_error = "resumed turn ended before its outcome was confirmed"

        async def _send_control_event(event: RuntimeEvent) -> None:
            await self._send_runtime_event(
                ws,
                event,
                send_lock,
                streaming=False,
                sequence=0,
            )

        outcome_tracker = _TurnOutcomeTracker()
        try:
            if request.req_method == ReqMethod.CHAT_ANSWER:
                events = await runtime.answer_interaction(
                    request,
                    trigger_hook=False,
                    on_control_event=_send_control_event,
                )
            else:
                events = await runtime.invoke(
                    request,
                    trigger_hook=False,
                    on_control_event=_send_control_event,
                )

            for event in events:
                outcome_tracker.observe(event)
                await self._persist_repeated_session_question(event, resume_state)
                await self._send_runtime_event(
                    ws,
                    event,
                    send_lock,
                    streaming=False,
                    sequence=0,
                )
            if resume_state is not None and resume_state.waiting_user:
                outcome_tracker.waiting_user = True
            resume_outcome = outcome_tracker.outcome()
            resume_error = (
                outcome_tracker.error
                if resume_outcome == "failed"
                else outcome_tracker.unconfirmed_error()
                if resume_outcome == "unknown"
                else ""
            )
        except _UNDELIVERED_ANSWER_ERRORS as exc:
            resume_state = await self._message_settled_by_refused_answer(request, resume_state, exc)
            raise
        finally:
            try:
                await self._finalize_session_message_resume(
                    request,
                    resume_state,
                    outcome=resume_outcome,
                    error=resume_error,
                )
            except Exception:  # noqa: BLE001
                logger.exception(
                    "[SessionMessaging] failed to finalize resumed unary turn: "
                    "request_id=%s",
                    request.request_id,
                )
        logger.info(
            "[AgentWebSocketServer] 非流式响应已发送: request_id=%s",
            request.request_id,
        )


    async def _handle_stream(
        self, ws: Any, request: AgentRequest, send_lock: asyncio.Lock
    ) -> None:
        await self._handle_stream_impl(ws, request, send_lock)

    async def _handle_heartbeat_job(
        self,
        ws: Any,
        request: AgentRequest,
        send_lock: asyncio.Lock,
    ) -> None:
        """Serve the stable heartbeat.job.* API from the local Rail runtime."""
        from jiuwenswarm.agents.harness.code.rails.heartbeat.runtime import (
            HeartbeatRuntimeUnavailableError,
        )

        params = request.params if isinstance(request.params, dict) else {}
        action = str(params.get("action") or "").strip()
        data = params.get("data") if isinstance(params.get("data"), dict) else {}
        effective_user_id = str(request.user_id or "").strip()
        if not effective_user_id and request.session_id:
            effective_user_id = str(
                (get_session_metadata(request.session_id) or {}).get("user_id") or ""
            ).strip()
        try:
            result = await self._heartbeat_runtime.handle_operation(
                action,
                data,
                channel_id=request.channel_id or "web",
                session_id=request.session_id or "",
                user_id=effective_user_id,
                source=("tui_rpc" if request.channel_id == "tui" else "web_rpc"),
            )
            response = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=True,
                payload={"result": result},
                metadata=request.metadata,
            )
        except PermissionError as exc:
            response = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=False,
                payload={"error": str(exc), "code": "FORBIDDEN"},
                metadata=request.metadata,
            )
        except KeyError as exc:
            response = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=False,
                payload={"error": str(exc).strip("'"), "code": "NOT_FOUND"},
                metadata=request.metadata,
            )
        except ValueError as exc:
            response = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=False,
                payload={"error": str(exc), "code": "BAD_REQUEST"},
                metadata=request.metadata,
            )
        except HeartbeatRuntimeUnavailableError as exc:
            response = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=False,
                payload={"error": str(exc), "code": "SERVICE_UNAVAILABLE"},
                metadata=request.metadata,
            )
        except RuntimeError as exc:
            response = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=False,
                payload={"error": str(exc), "code": "CONFLICT"},
                metadata=request.metadata,
            )
        wire = encode_agent_response_for_wire(
            response,
            response_id=request.request_id,
        )
        async with send_lock:
            await send_wire_payload(ws, wire)

    async def execute_internal_heartbeat(self, request: AgentRequest) -> None:
        """Execute an AgentServer-owned Heartbeat through the shared Runtime."""
        channel_id = request.channel_id or "web"
        params = request.params if isinstance(request.params, dict) else {}
        prompt = str(params.get("content") or params.get("query") or "")
        route_metadata = dict(request.metadata or {})
        await self.send_push(
            {
                "request_id": request.request_id,
                "channel_id": channel_id,
                "session_id": request.session_id,
                "payload": {
                    "event_type": "chat.processing_status",
                    "session_id": request.session_id,
                    "is_processing": True,
                    "is_complete": False,
                    "content": prompt,
                },
                "is_complete": False,
                "metadata": request.metadata,
            }
        )

        processing_finished = False

        def _retain_agent(agent: Any) -> None:
            self._heartbeat_runtime.retain_agent(
                request.session_id or "default",
                agent,
            )

        runtime_stream = self._execution_runtime().stream(
            request,
            trigger_hook=False,
            background=True,
            on_agent_ready=_retain_agent,
        )
        try:
            async for event in runtime_stream:
                payload = (
                    dict(event.payload)
                    if isinstance(event.payload, dict)
                    else event.payload
                )
                event_type = (
                    str(payload.get("event_type") or "")
                    if isinstance(payload, dict)
                    else ""
                )
                # 模型/Agent 级失败会以 chat.error / execution.error / team.error
                # 等事件类型送达，且 ok 默认 True（RuntimeEvent.from_agent_message）。
                # 仅靠 event.ok 会漏判这类终端失败，导致心跳本轮被误记为
                # succeeded（界面显示「上次运行成功」）。与
                # execute_internal_session_message / cron scheduler 对齐，按
                # event_type 识别终端错误。
                if not event.ok or event_type in TERMINAL_ERROR_EVENT_TYPES:
                    payload = dict(payload or {})
                    payload["event_type"] = "chat.error"
                    payload["error"] = str(
                        payload.get("error")
                        or payload.get("message")
                        or "Runtime execution failed"
                    )
                pushed_event_type = (
                    str(payload.get("event_type") or "")
                    if isinstance(payload, dict)
                    else ""
                )
                # IM channels do not render runtime telemetry; forwarding it
                # duplicates the answer that chat.final already delivered.
                if should_skip_heartbeat_push(
                    pushed_event_type,
                    event.channel_id or channel_id,
                ):
                    continue
                is_processing_start = (
                    isinstance(payload, dict)
                    and payload.get("event_type") == "chat.processing_status"
                    and bool(payload.get("is_processing"))
                )
                if is_processing_start and not str(payload.get("content") or ""):
                    payload = {**payload, "content": prompt}
                finishes_processing = (
                    isinstance(payload, dict)
                    and payload.get("event_type") == "chat.processing_status"
                    and payload.get("is_processing") is False
                )
                pushed = await self.send_push(
                    {
                        "request_id": event.request_id,
                        "channel_id": event.channel_id or channel_id,
                        "session_id": event.session_id or request.session_id,
                        "payload": payload,
                        "agent_ref": event.agent_ref,
                        "is_complete": event.is_complete,
                        "metadata": merge_heartbeat_push_metadata(
                            route_metadata, event.metadata
                        ),
                    }
                )
                if finishes_processing and pushed:
                    processing_finished = True
                if not event.ok or event_type in TERMINAL_ERROR_EVENT_TYPES:
                    error_value = (
                        payload.get("error")
                        if isinstance(payload, dict)
                        else None
                    )
                    raise RuntimeError(
                        str(error_value or "Runtime execution failed")
                    )
        finally:
            try:
                await runtime_stream.aclose()
            finally:
                if not processing_finished:
                    await self.send_push(
                        {
                            "request_id": request.request_id,
                            "channel_id": channel_id,
                            "session_id": request.session_id,
                            "payload": {
                                "event_type": "chat.processing_status",
                                "session_id": request.session_id,
                                "is_processing": False,
                                "is_complete": True,
                            },
                            "is_complete": False,
                            "metadata": request.metadata,
                        }
                    )

    async def _push_session_message_status(
        self, record: SessionMessageRecord
    ) -> None:
        """Push a mailbox status hint using the target Session's saved route."""

        message = build_server_push_message(
            session_id=record.target_session_id,
            request_id=record.execution_request_id or record.message_id,
            payload={
                "event_type": "session.message.updated",
                "message": {
                    "message_id": record.message_id,
                    "source_session_id": record.source_session_id,
                    "source_title": record.source_title_snapshot,
                    "target_session_id": record.target_session_id,
                    "chain_id": record.chain_id,
                    "hop_count": record.hop_count,
                    "status": record.status,
                    "input_mode": record.input_mode,
                    "created_at": record.created_at,
                    "started_at": record.started_at,
                    "finished_at": record.finished_at,
                    "error_code": record.last_error_code,
                    "error": record.last_error,
                },
            },
            fallback_channel_id="web",
        )
        if message["channel_id"] == "web":
            message["payload"]["message"]["content"] = record.content
        message.setdefault("metadata", {})[SESSION_MESSAGE_OWNER_SCOPE_METADATA_KEY] = record.owner_scope_id
        message["metadata"][SESSION_MESSAGE_ANONYMOUS_OWNER_METADATA_KEY] = False
        if record.owner_scope_id == "local":
            target_metadata = await asyncio.to_thread(
                get_session_metadata,
                record.target_session_id,
                cache_bust=True,
                enable_writeback=False,
            )
            if not target_metadata or str(target_metadata.get("user_id") or "").strip() not in {"", "local"}:
                return
            message["metadata"][SESSION_MESSAGE_ANONYMOUS_OWNER_METADATA_KEY] = not bool(
                str(target_metadata.get("user_id") or "").strip()
            )
        await self.send_push(message)

    async def execute_internal_session_message(
        self, record: SessionMessageRecord
    ) -> SessionMessageExecutionResult:
        """Execute one claimed mailbox record in its target product Session."""

        metadata = get_session_metadata(
            record.target_session_id,
            cache_bust=True,
            enable_writeback=False,
        )
        mode = deprecate_mode(metadata.get("mode")) if metadata else ""
        channel_id = str(metadata.get("channel_id") or "").strip().lower()
        # Missing metadata, unsupported mode/channel, and Cron targets are unavailable.
        target_unsupported = (
            not metadata
            or not (is_single_agent_mode(mode) or is_team_mode(mode))
            or channel_id not in {"web", "tui"}
            or bool(str(metadata.get("cron_id") or "").strip())
        )
        if target_unsupported:
            return SessionMessageExecutionResult(
                status="failed",
                error_code="UNSUPPORTED_TARGET",
                error="target Session no longer supports Agent messaging",
            )

        stored_user_id = str(metadata.get("user_id") or "").strip()
        owner_matches = (
            not stored_user_id
            if record.owner_scope_id == "local"
            else stored_user_id == record.owner_scope_id
        )
        if not owner_matches:
            return SessionMessageExecutionResult(
                status="failed",
                error_code="NOT_FOUND_OR_FORBIDDEN",
                error="target Session ownership changed before execution",
            )

        from jiuwenswarm.enterprise.config.preferred_language import (
            resolve_preferred_language_async,
        )

        preferred_lang = await resolve_preferred_language_async(stored_user_id or None)
        cross_session = {
            "message_id": record.message_id,
            "source_session_id": record.source_session_id,
            "source_request_id": record.source_request_id,
            "source_tool_call_id": record.source_tool_call_id,
            "source_title": record.source_title_snapshot,
            "chain_id": record.chain_id,
            "parent_message_id": record.parent_message_id,
            "hop_count": record.hop_count,
            "reply_requested": record.reply_requested,
            "language": preferred_lang,
        }
        params: dict[str, Any] = {
            "query": record.content,
            "mode": mode,
            SESSION_MESSAGE_INTERNAL_KEY: cross_session,
        }
        if record.input_mode:
            params["input_mode"] = record.input_mode
        for key in ("project_id", "project_dir", "work_mode"):
            value = metadata.get(key)
            if value is not None and str(value).strip():
                params[key] = value
        model_name = metadata.get("model")
        if isinstance(model_name, str) and model_name.strip():
            params["model_name"] = model_name.strip()

        request = AgentRequest(
            request_id=record.execution_request_id,
            channel_id=channel_id,
            session_id=record.target_session_id,
            req_method=ReqMethod.CHAT_SEND,
            params=params,
            is_stream=True,
            timestamp=_dt.datetime.now(_dt.timezone.utc).timestamp(),
            metadata={SESSION_MESSAGE_INTERNAL_KEY: cross_session},
            user_id=stored_user_id,
        )

        execution_scope = getattr(getattr(self, "_current_ws", None), "execution_scope", None)
        if callable(execution_scope):
            with execution_scope(request):
                return await self._run_internal_session_message(record, request, channel_id, cross_session)
        return await self._run_internal_session_message(record, request, channel_id, cross_session)

    async def _run_internal_session_message(
        self, record: SessionMessageRecord, request: AgentRequest,
        channel_id: str, cross_session: dict[str, Any],
    ) -> SessionMessageExecutionResult:
        mode = deprecate_mode(request.params.get("mode")) if isinstance(request.params, dict) else ""
        public_cross_session = {
            **cross_session,
            "content": record.content,
        }

        def _with_cross_session_marker(
            payload: dict[str, Any],
            *,
            request_id: str,
        ) -> dict[str, Any]:
            if payload.get("event_type") == "chat.input_received":
                # This input has its own author and message association, even
                # when the receiving task was started by another mailbox item.
                return payload
            return {
                **payload,
                # ask_user 等事件的 request_id 是交互关联 ID，不能覆盖；
                # 后台轮自身的稳定身份单独使用 turn_request_id。
                "request_id": payload.get("request_id") or request_id,
                "turn_request_id": request_id,
                "message_origin": SESSION_MESSAGE_ORIGIN,
                "session_message_id": record.message_id,
                "cross_session": public_cross_session,
            }

        async def start_processing() -> None:
            await self.send_push(
                build_server_push_message(
                    session_id=record.target_session_id,
                    request_id=request.request_id,
                    payload=_with_cross_session_marker(
                        {
                            "event_type": "chat.processing_status",
                            "session_id": record.target_session_id,
                            "is_processing": True,
                            "is_complete": False,
                            "content": record.content,
                        },
                        request_id=request.request_id,
                    ),
                    fallback_channel_id=channel_id,
                )
            )

        supplemental_delivery = record.input_mode == "steer"
        delivered = False
        delivery_error_code = ""
        if not supplemental_delivery:
            await start_processing()

        outcome_tracker = _TurnOutcomeTracker()
        waiting = False
        processing_finished = False
        runtime = self._execution_runtime()
        if supplemental_delivery:
            # Resume persisted idle Sessions through the public lifecycle API.
            await runtime.start()
            await runtime.create_or_resume_session(
                channel_id=channel_id, session_id=record.target_session_id,
            )
        runtime_stream = runtime.stream(
            request,
            trigger_hook=False,
            background=not supplemental_delivery,
        )
        stream_completed = False
        try:
            async for event in runtime_stream:
                payload = (
                    dict(event.payload)
                    if isinstance(event.payload, dict)
                    else event.payload
                )
                event_type = (
                    str(payload.get("event_type") or "")
                    if isinstance(payload, dict)
                    else ""
                )
                if supplemental_delivery and event.ok and event_type == "runtime.accepted":
                    if payload.get("input_delivery") == "chat":
                        supplemental_delivery = False
                        await start_processing()
                    elif payload.get("input_boundary") == "stream":
                        delivered = True
                        continue
                elif supplemental_delivery and event.ok and event_type == "team.input.accepted":
                    # Team targets acknowledge with ``team.input.accepted``
                    # instead of ``runtime.accepted``: the input has entered
                    # the Team and its output arrives via the team broadcast,
                    # so this stream stays receipt-only. Publish the
                    # processing frame (cross-session marked) so the frontend
                    # renders the input turn; without it the bubble only
                    # appears after a history reload.
                    await start_processing()
                    delivered = True
                    continue
                elif supplemental_delivery and event.ok and event_type == "chat.processing_status_deferred":
                    # A team follow-up delivered into an already-running Team
                    # stream ends with the deferred marker instead of the
                    # accepted receipt. The input was injected by interact(),
                    # so publish the same processing frame for its turn.
                    # (First-request submit-only streams hit the accepted
                    # branch above first and skip this marker via continue.)
                    await start_processing()
                    delivered = True
                    continue
                elif record.input_mode == "steer" and event.ok and event_type == "runtime.accepted":
                    service = getattr(self, "_session_message_service", None)
                    if service is not None:
                        service.on_steering_fallback_started(record)
                outcome_tracker.observe(event)
                if not event.ok or event_type in TERMINAL_ERROR_EVENT_TYPES:
                    error_payload = dict(payload or {})
                    error_payload["event_type"] = "chat.error"
                    error_payload["error"] = str(
                        error_payload.get("error")
                        or error_payload.get("message")
                        or "Runtime execution failed"
                    )
                    payload = error_payload
                    delivery_error_code = str(error_payload.get("code") or "")
                    outcome_tracker.fail(str(error_payload.get("error") or ""))
                if supplemental_delivery:
                    # Receipt-only delivery does not own target task output or
                    # its processing/history completion. The original stream
                    # publishes the ordered, source-tagged input boundary.
                    continue
                if (
                    isinstance(payload, dict)
                    and payload.get("event_type") in USER_INTERACTION_EVENTS
                ):
                    interrupt_request_id = str(payload.get("request_id") or "").strip()
                    interrupt_source = str(payload.get("source") or "").strip()
                    service = getattr(self, "_session_message_service", None)
                    if not interrupt_request_id:
                        outcome_tracker.fail(
                            "Runtime emitted an uncorrelated user question"
                        )
                    elif service is None:
                        outcome_tracker.fail("Session message service is unavailable")
                    elif not waiting:
                        # One question is enough: an answer to any question of
                        # the pause finds the message (resumed_interactions).
                        waiting = await service.mark_waiting(
                            record.message_id,
                            interrupt_request_id=interrupt_request_id,
                            interrupt_source=interrupt_source,
                        )
                        if not waiting:
                            outcome_tracker.fail(
                                "Failed to persist user-question correlation"
                            )
                    if outcome_tracker.saw_error:
                        payload = {
                            "event_type": "chat.error",
                            "error": outcome_tracker.error,
                        }
                if isinstance(payload, dict):
                    payload = _with_cross_session_marker(
                        payload,
                        request_id=event.request_id or request.request_id,
                    )
                    processing_finished = (
                        processing_finished
                        or (
                            payload.get("event_type") == "chat.processing_status"
                            and payload.get("is_processing") is False
                        )
                    )
                push = build_server_push_message(
                    session_id=record.target_session_id,
                    request_id=event.request_id or request.request_id,
                    payload=payload if isinstance(payload, dict) else {},
                    fallback_channel_id=channel_id,
                )
                push["is_complete"] = event.is_complete
                await self.send_push(push)
            stream_completed = True
        finally:
            try:
                await runtime_stream.aclose()
            finally:
                try:
                    team_processing_handed_off = (
                        is_team_mode(mode)
                        and outcome_tracker.saw_team_input_accepted
                    )
                    if (
                        not supplemental_delivery
                        and not processing_finished
                        and not team_processing_handed_off
                    ):
                        await self.send_push(
                            build_server_push_message(
                                session_id=record.target_session_id,
                                request_id=request.request_id,
                                payload=_with_cross_session_marker(
                                    {
                                        "event_type": "chat.processing_status",
                                        "session_id": record.target_session_id,
                                        "is_processing": False,
                                        "is_complete": True,
                                    },
                                    request_id=request.request_id,
                                ),
                                fallback_channel_id=channel_id,
                            )
                        )
                finally:
                    if not stream_completed or outcome_tracker.outcome() in {
                        "failed", "unknown"
                    }:
                        release = getattr(
                            runtime, "release_session_message_interactions", None
                        )
                        if callable(release):
                            await release(
                                record.target_session_id, request_id=request.request_id
                            )

        if is_team_mode(mode) and outcome_tracker.saw_team_input_accepted:
            return SessionMessageExecutionResult(status="delivered")

        if supplemental_delivery:
            if outcome_tracker.outcome() == "failed":
                return SessionMessageExecutionResult(
                    status="unknown" if delivery_error_code == "SESSION_INPUT_DELIVERY_UNKNOWN" else "failed",
                    error_code=delivery_error_code or "DELIVERY_FAILED",
                    error=outcome_tracker.error or "Runtime rejected supplemental input",
                )
            if delivered:
                return SessionMessageExecutionResult(status="delivered")
            return SessionMessageExecutionResult(
                status="unknown", error_code="DELIVERY_NOT_CONFIRMED",
                error="Runtime did not confirm supplemental delivery",
            )

        outcome = outcome_tracker.outcome()
        terminal_status = {
            "succeeded": "success",
            "failed": "failed",
            "waiting_user": "waiting_user",
            "unknown": "unknown",
        }[outcome]
        try:
            receipt = enqueue_history_request_completion(
                record.target_session_id,
                request.request_id,
                terminal_status=terminal_status,
            )
            if receipt is not None:
                await wait_for_history_receipt(receipt, timeout=5.0)
        except BaseException:
            if outcome == "waiting_user":
                release = getattr(runtime, "release_session_message_interactions", None)
                if callable(release):
                    await release(
                        record.target_session_id, request_id=request.request_id
                    )
            raise

        if outcome == "failed":
            return SessionMessageExecutionResult(
                status="failed",
                error_code="EXECUTION_FAILED",
                error=outcome_tracker.error or "Runtime execution failed",
            )
        if outcome == "unknown":
            return SessionMessageExecutionResult(
                status="unknown",
                error_code="EXECUTION_NOT_COMPLETED",
                error=outcome_tracker.unconfirmed_error(),
            )
        if outcome == "waiting_user":
            return SessionMessageExecutionResult(status="waiting_user")
        return SessionMessageExecutionResult(
            status="delivered" if is_team_mode(mode) else "succeeded"
        )

    async def _handle_stream_impl(
        self, ws: Any, request: AgentRequest, send_lock: asyncio.Lock
    ) -> None:
        """流式处理：调用 process_message_stream，逐条发送 E2AResponse 线 JSON。"""
        session_id = self._organization_stream_key(request)
        targeted_expert = self._is_targeted_expert_chat(request)
        resume_state = None if targeted_expert else await self._open_session_message_resume(request)
        resume_outcome = "unknown"
        resume_error = "resumed turn ended before its outcome was confirmed"
        current_task = asyncio.current_task()
        stream_stop_event = asyncio.Event()
        request = AgentRuntime.normalize_request(request)
        uses_session_runtime = AgentRuntime.uses_session_runtime(request)
        if current_task is not None and (targeted_expert or not uses_session_runtime):
            self._session_stream_tasks.setdefault(session_id, {})[current_task] = stream_stop_event
            if targeted_expert:
                if not hasattr(self, "_expert_stream_requests"):
                    self._expert_stream_requests = {}
                self._expert_stream_requests[current_task] = request

        chunk_count = 0
        outcome_tracker = _TurnOutcomeTracker()
        keepalive = _StreamKeepalive(
            ws,
            request,
            send_lock,
        )
        runtime_stream: Any | None = None

        async def _send_control_event(event: RuntimeEvent) -> None:
            await self._send_runtime_event(
                ws,
                event,
                send_lock,
                streaming=True,
                sequence=chunk_count,
            )
        try:
            if targeted_expert:
                from jiuwenswarm.server.runtime.organization_execution import (
                    OrganizationTurn,
                    register_turn,
                )

                register_turn(OrganizationTurn(
                    str(request.session_id or ""), str(request.params["target_team_id"]),
                    request.request_id, "org_expert_direct",
                ))
                runtime_stream = self._targeted_expert_runtime_stream(request)
            else:
                runtime_stream = self._execution_runtime().stream(
                    request,
                    trigger_hook=False,
                    on_control_event=_send_control_event,
                )
            keepalive.start()
            async for event in runtime_stream:
                # Runtime control events normally use the callback above. Keep
                # compatibility with custom Runtime implementations without
                # consuming a wire sequence number or resetting the keepalive timer.
                if event.event_type == PLAN_MODE_EXITED_EVENT_TYPE:
                    await _send_control_event(event)
                    continue
                outcome_tracker.observe(event)
                await self._persist_repeated_session_question(event, resume_state)
                chunk_count += 1
                # 通知 keepalive 有真实 chunk 发送，重置空闲计时。
                keepalive.notify_activity(terminal=event.is_complete)
                try:
                    sent_original = await self._send_runtime_event(
                        ws,
                        event,
                        send_lock,
                        streaming=True,
                        sequence=chunk_count - 1,
                    )
                    if not sent_original:
                        logger.warning(
                            "[AgentWebSocketServer] 流式响应因单个 chunk 超限而停止: "
                            "request_id=%s seq=%s",
                            request.request_id,
                            chunk_count - 1,
                        )
                        return
                except WebSocketConnectionClosed:
                    logger.info(
                        "[AgentWebSocketServer] 流式响应停止，WebSocket 已关闭: request_id=%s",
                        request.request_id,
                    )
                    return
            if resume_state is not None and resume_state.waiting_user:
                outcome_tracker.waiting_user = True
            resume_outcome = outcome_tracker.outcome()
            resume_error = (
                outcome_tracker.error
                if resume_outcome == "failed"
                else outcome_tracker.unconfirmed_error()
                if resume_outcome == "unknown"
                else ""
            )
        except _UNDELIVERED_ANSWER_ERRORS as exc:
            resume_state = await self._message_settled_by_refused_answer(request, resume_state, exc)
            raise
        finally:
            try:
                # 尽早阻止新的 keepalive；Runtime 清理仍先完成，以尽快释放其资源。
                keepalive.signal_stop()
                try:
                    if runtime_stream is not None:
                        close_stream = getattr(runtime_stream, "aclose", None)
                        if callable(close_stream):
                            await close_stream()
                finally:
                    try:
                        # 显式停止并唤醒 keepalive；Task.cancel 只作为有界的兜底。
                        await keepalive.stop()
                    finally:
                        # 清除自身的宿主生命周期记录；同 session 的其它请求不受影响。
                        entries = self._session_stream_tasks.get(session_id)
                        getattr(self, "_expert_stream_requests", {}).pop(current_task, None)
                        if entries is not None and current_task is not None:
                            entries.pop(current_task, None)
                            if not entries:
                                self._session_stream_tasks.pop(session_id, None)
                        if targeted_expert:
                            from jiuwenswarm.server.runtime.organization_execution import (
                                unregister_turn,
                            )

                            unregister_turn()
            finally:
                try:
                    await self._finalize_session_message_resume(
                        request,
                        resume_state,
                        outcome=resume_outcome,
                        error=resume_error,
                    )
                except Exception:  # noqa: BLE001
                    logger.exception(
                        "[SessionMessaging] failed to finalize resumed stream turn: "
                        "request_id=%s",
                        request.request_id,
                    )
        logger.info(
            "[AgentWebSocketServer] 流式响应已发送: request_id=%s 共 %s 个 chunk",
            request.request_id,
            chunk_count,
        )

    async def _answer_calls_no_client_runs(
        self, session_id: str, channel_id: str, owner_id: str, pending: list[dict[str, Any]],
    ) -> None:
        """Resume a conversation that no client stayed attached to, its client tool calls unanswerable.

        Each pending call is answered ``{"status": "client_gone"}``, which
        agent-core turns into a retryable tool error; the turn goes on in the
        conversation's mode, and its output goes to the conversation's viewers.
        """
        from openjiuwen.core.foundation.tool import ClientToolStatus

        answers = [
            {"interrupt_id": payload["interrupt_id"], "request_id": payload["request_id"],
             "result": {"status": ClientToolStatus.CLIENT_GONE.value}}
            for payload in pending
        ]
        request = AgentRequest(
            request_id=f"client-gone-{uuid.uuid4().hex[:12]}",
            channel_id=channel_id,
            session_id=session_id,
            user_id=owner_id,
            req_method=ReqMethod.CHAT_SEND,
            is_stream=True,
            params={"source": CLIENT_TOOL_INTERRUPT_SOURCE, "answers": answers},
        )
        logger.info("[AgentWebSocketServer] answering %d client tool call(s) no client runs: session_id=%s",
                    len(answers), session_id)
        resume_state = await self._open_session_message_resume(request)
        outcome_tracker = _TurnOutcomeTracker()
        outcome, error = "unknown", "resumed turn ended before its outcome was confirmed"
        try:
            async for event in self._execution_runtime().stream(request, trigger_hook=False):
                outcome_tracker.observe(event)
                await self._persist_repeated_session_question(event, resume_state)
                message = build_server_push_message(
                    session_id=session_id,
                    request_id=event.request_id or request.request_id,
                    payload=event.payload if isinstance(event.payload, dict) else {},
                    fallback_channel_id=channel_id,
                )
                await self.send_push(message)
            if resume_state is not None and resume_state.waiting_user:
                outcome_tracker.waiting_user = True
            outcome = outcome_tracker.outcome()
            error = (outcome_tracker.error if outcome == "failed"
                     else outcome_tracker.unconfirmed_error() if outcome == "unknown" else "")
        except _UNDELIVERED_ANSWER_ERRORS as exc:
            resume_state = await self._message_settled_by_refused_answer(request, resume_state, exc)
            raise
        finally:
            await self._finalize_session_message_resume(request, resume_state, outcome=outcome, error=error)

    async def _persist_repeated_session_question(
        self,
        event: RuntimeEvent,
        resume_state: _SessionMessageResumeState | None,
    ) -> None:
        if resume_state is None or event.event_type not in USER_INTERACTION_EVENTS:
            return
        service = getattr(self, "_session_message_service", None)
        if service is None:
            return
        next_request_id = str(event.payload.get("request_id") or "").strip()
        if not next_request_id:
            raise RuntimeError("Runtime emitted an uncorrelated follow-up question")
        persisted = await service.rebind_waiting_question(
            resume_state.message_id,
            interrupt_request_id=next_request_id,
            interrupt_source=str(event.payload.get("source") or "").strip(),
        )
        if not persisted:
            raise RuntimeError("Failed to persist follow-up question correlation")
        resume_state.waiting_user = True

    # Public alias for ServerContext (G.CLS.11).
    persist_repeated_session_question = _persist_repeated_session_question

    async def _open_session_message_resume(
        self,
        request: AgentRequest,
    ) -> _SessionMessageResumeState | None:
        """Capture the mailbox identity before executing an interrupt answer."""

        from jiuwenswarm.agents.harness.common.rails.interrupt.interrupt_helpers import (
            is_interrupt_resume_payload,
        )

        if not is_interrupt_resume_payload(request.params):
            return None
        service = getattr(self, "_session_message_service", None)
        if service is None:
            return None
        target_session_id = request.session_id or "default"
        record = await service.find_waiting_for_pause(
            target_session_id,
            self._execution_runtime().resumed_interactions(request),
        )
        if record is None:
            return None
        request.trusted_session_message_route = {
            "message_id": record.message_id,
            "chain_id": record.chain_id,
            "parent_message_id": record.parent_message_id,
            "hop_count": record.hop_count,
        }
        return _SessionMessageResumeState(
            message_id=record.message_id,
            target_session_id=target_session_id,
        )

    # Public alias for ServerContext (G.CLS.11).
    open_session_message_resume = _open_session_message_resume

    async def _message_settled_by_refused_answer(
        self,
        request: AgentRequest,
        resume_state: _SessionMessageResumeState | None,
        exc: Exception,
    ) -> _SessionMessageResumeState | None:
        """The mailbox item a refused answer settles itself, if no other delivery will.

        A duplicate of an answer in flight, or an answer to a pause another
        answer resumed and moved on to a follow-up question, leaves the item to
        that delivery. An answer whose pause is gone, as after a restart,
        settles the item it opened as ``unknown``.
        """
        # A refused client tool resume raises ClientToolAnswerMismatch from the coordinator's error.
        in_flight = isinstance(exc, AnswerInFlightError) or isinstance(exc.__cause__, AnswerInFlightError)
        if resume_state is None or in_flight:
            return None
        service = getattr(self, "_session_message_service", None)
        if service is None:
            return None
        record = await service.find_waiting_for_pause(
            resume_state.target_session_id,
            self._execution_runtime().resumed_interactions(request),
        )
        return resume_state if record is not None and record.message_id == resume_state.message_id else None

    async def _finalize_session_message_resume(
        self,
        request: AgentRequest,
        resume_state: _SessionMessageResumeState | None,
        *,
        outcome: str,
        error: str,
    ) -> None:
        """Persist history and resolve a resumed mailbox item exactly once."""

        if resume_state is None:
            return
        if outcome not in {"succeeded", "failed", "waiting_user", "unknown"}:
            raise ValueError(f"unsupported resumed-turn outcome: {outcome}")

        terminal_status = {
            "succeeded": "success",
            "failed": "failed",
            "waiting_user": "waiting_user",
            "unknown": "unknown",
        }[outcome]
        error_code = (
            "EXECUTION_FAILED"
            if outcome == "failed"
            else "RESUME_OUTCOME_UNKNOWN"
            if outcome == "unknown"
            else ""
        )
        try:
            receipt = enqueue_history_request_completion(
                resume_state.target_session_id,
                request.request_id,
                terminal_status=terminal_status,
            )
            if receipt is not None:
                await wait_for_history_receipt(receipt, timeout=5.0)
        except Exception as exc:  # noqa: BLE001
            outcome = "unknown"
            error_code = "HISTORY_PERSISTENCE_UNCONFIRMED"
            error = f"history completion was not confirmed: {exc}"

        if outcome == "waiting_user":
            return
        service = getattr(self, "_session_message_service", None)
        if service is None:
            return
        await service.finalize_waiting_message(
            message_id=resume_state.message_id,
            target_session_id=resume_state.target_session_id,
            status=outcome,
            error_code=error_code,
            error=error,
        )
        if outcome in {"failed", "unknown"}:
            release = getattr(
                self._execution_runtime(), "release_session_message_interactions", None
            )
            if callable(release):
                await release(
                    resume_state.target_session_id,
                    request_id=f"session-message-{resume_state.message_id}",
                )

    # Public alias for ServerContext (G.CLS.11).
    finalize_session_message_resume = _finalize_session_message_resume

    def _execution_runtime(self) -> AgentRuntime:
        runtime = getattr(self, "_runtime", None)
        manager = getattr(self, "_agent_manager", None)
        if runtime is None or runtime.agent_manager is not manager:
            runtime = self._build_runtime(
                agent_manager=manager,
                plan_controller=_SERVER_PLAN_CONTROLLER,
                reuse_dependencies=True,
            )
            self._runtime = runtime
            runtime.set_session_message_service(
                getattr(self, "_session_message_service", None)
            )
        return runtime

    async def _send_runtime_event(
        self,
        ws: Any,
        event: RuntimeEvent,
        send_lock: asyncio.Lock,
        *,
        streaming: bool,
        sequence: int,
    ) -> bool:
        if event.event_type == PLAN_MODE_EXITED_EVENT_TYPE:
            await self.send_push(
                {
                    "channel_id": event.channel_id,
                    "session_id": event.session_id,
                    "payload": event.payload,
                }
            )
            return True
        if not event.ok and event.event_type == "runtime.error":
            # Before Runtime extraction, an Agent execution exception escaped
            # to the AgentServer request boundary and was encoded as a unary
            # AgentResponse error even for a streaming request. Keep that
            # external wire contract; ``runtime.error`` is an internal Runtime
            # event used by in-process clients and must not leak onto E2A.
            error_value = (
                event.payload.get("error")
                if isinstance(event.payload, dict)
                else None
            )
            message = AgentResponse(
                request_id=event.request_id,
                channel_id=event.channel_id,
                ok=False,
                payload={
                    "error": str(
                        error_value
                        if error_value is not None
                        else "Runtime execution failed"
                    ),
                    **({"code": event.payload["code"]}
                       if isinstance(event.payload, dict) and isinstance(event.payload.get("code"), str) else {}),
                },
                agent_ref=event.agent_ref,
                metadata=event.metadata,
            )
            wire = encode_agent_response_for_wire(
                message,
                response_id=event.request_id,
            )
            wire["session_id"] = event.session_id
        elif streaming:
            payload = dict(event.payload) if event.payload is not None else None
            if not event.ok:
                # AgentResponseChunk has no `ok` field. Reuse the established
                # chat.error contract so the E2A codec preserves failed status.
                payload = dict(payload or {})
                payload["event_type"] = "chat.error"
                payload.setdefault("error", "Runtime execution failed")
            if isinstance(payload, dict) and payload.get("event_type") == "chat.error":
                # 集群的失败是 ok 事件里的 chat.error（team.error 转过来的），也要分类
                self._annotate_model_error(payload, event.session_id)
            message = AgentResponseChunk(
                request_id=event.request_id,
                channel_id=event.channel_id,
                payload=payload,
                is_complete=event.is_complete,
                agent_ref=event.agent_ref,
                metadata=event.metadata,
            )
            wire = encode_agent_chunk_for_wire(
                message,
                response_id=event.request_id,
                sequence=sequence,
            )
        else:
            message = AgentResponse(
                request_id=event.request_id,
                channel_id=event.channel_id,
                ok=event.ok,
                payload=event.payload,
                agent_ref=event.agent_ref,
                metadata=event.metadata,
            )
            wire = encode_agent_response_for_wire(
                message,
                response_id=event.request_id,
            )
        async with send_lock:
            return await send_wire_payload(ws, wire)

    # Public alias for ServerContext (G.CLS.11).
    send_runtime_event = _send_runtime_event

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

        limit = max(1, min(limit, 200))
        offset = max(0, offset)

        try:
            sessions, total = get_all_sessions_metadata(limit=limit, offset=offset)
        except Exception as exc:
            logger.warning("[AgentWebSocketServer] 获取会话列表失败: %s", exc)
            sessions, total = [], 0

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
        from jiuwenswarm.server.runtime.session.session_rename import (
            apply_session_rename,
        )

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

    async def _handle_session_rebind_project(
        self, ws: Any, request: AgentRequest, send_lock: asyncio.Lock
    ) -> None:
        """处理 session.rebind_project：TUI /workspace set 切换工作目录时重绑当前会话。

        AgentServer 拥有会话运行态与 metadata 写入权，因此重绑必须在 AgentServer
        完成：分离部署 / user_id 隔离目录时，Gateway 本地写不会落到 AgentServer
        所在的会话目录。本 handler 复用 ``find_or_create_code_project_for_tui_params``
        解析/创建新目录对应的 code 项目，再 ``rebind_session_project`` 强制更新
        metadata（含 channel_metadata.project_dir/cwd，保证 /resume current-dir 过滤
        正确归位）。下一轮 chat.send 会读到新 project_dir 并据此重选 agent 实例。
        """
        from jiuwenswarm.server.runtime.session.project_store import (
            find_or_create_code_project_for_tui_params,
        )
        from jiuwenswarm.server.runtime.session.session_metadata import (
            rebind_session_project,
        )

        sid = (request.session_id or "").strip()
        params = request.params if isinstance(request.params, dict) else {}
        candidate_dir = str(params.get("project_dir") or params.get("cwd") or "").strip()
        if not sid:
            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=False,
                payload={"error": "session_id is required", "code": "BAD_REQUEST"},
                metadata=request.metadata,
            )
        elif not candidate_dir:
            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=False,
                payload={"error": "project_dir is required", "code": "BAD_REQUEST"},
                metadata=request.metadata,
            )
        elif not get_session_metadata(sid):
            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=False,
                payload={"error": "session not found", "code": "NOT_FOUND"},
                metadata=request.metadata,
            )
        else:
            try:
                project = find_or_create_code_project_for_tui_params(
                    {"project_dir": candidate_dir}
                )
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "[AgentServer] session.rebind_project resolve project failed: %s",
                    exc,
                )
                resp = AgentResponse(
                    request_id=request.request_id,
                    channel_id=request.channel_id,
                    ok=False,
                    payload={
                        "error": str(exc),
                        "code": "PROJECT_RESOLVE_FAILED",
                    },
                    metadata=request.metadata,
                )
            else:
                if project is None:
                    resp = AgentResponse(
                        request_id=request.request_id,
                        channel_id=request.channel_id,
                        ok=False,
                        payload={
                            "error": "project_dir must be a non-empty absolute path",
                            "code": "BAD_REQUEST",
                        },
                        metadata=request.metadata,
                    )
                else:
                    previous_project_id = str(
                        (get_session_metadata(
                            sid, cache_bust=True, enable_writeback=False,
                        ) or {}).get("project_id") or ""
                    )
                    updated = rebind_session_project(
                        session_id=sid,
                        project_id=project.project_id,
                        project_dir=project.project_dir,
                        work_mode=project.work_mode,
                    )
                    if not updated:
                        resp = AgentResponse(
                            request_id=request.request_id,
                            channel_id=request.channel_id,
                            ok=False,
                            payload={"error": "session not found", "code": "NOT_FOUND"},
                            metadata=request.metadata,
                        )
                    else:
                        from jiuwenswarm.server.runtime.recommendation_host import (
                            active_recommendation_host,
                        )

                        try:
                            host = active_recommendation_host()
                            if (
                                host is not None
                                and previous_project_id
                                and previous_project_id != project.project_id
                            ):
                                await host.session_left_project(previous_project_id, sid)
                        except Exception:  # noqa: BLE001 - rebind already persisted
                            logger.warning(
                                "[AgentWebSocketServer] session rebind recommendation "
                                "hook failed: session_id=%s",
                                sid,
                                exc_info=True,
                            )
                        resp = AgentResponse(
                            request_id=request.request_id,
                            channel_id=request.channel_id,
                            ok=True,
                            payload={
                                "session_id": sid,
                                "project_id": project.project_id,
                                "project_dir": project.project_dir,
                                "project_name": project.name,
                                "work_mode": project.work_mode,
                            },
                            metadata=request.metadata,
                        )
        wire = encode_agent_response_for_wire(resp, response_id=request.request_id)
        async with send_lock:
            await send_wire_payload(ws, wire)

    async def _handle_session_input_intent(
        self,
        ws: Any,
        request: AgentRequest,
        send_lock: asyncio.Lock,
    ) -> None:
        """Publish a user input intent without naming optional consumers."""
        params = request.params if isinstance(request.params, dict) else {}
        session_id = str(params.get("session_id") or request.session_id or "").strip()
        intent_id = str(params.get("intent_id") or request.request_id or "").strip()
        if not session_id:
            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=False,
                payload={"error": "session_id is required", "code": "BAD_REQUEST"},
                metadata=request.metadata,
            )
        else:
            try:
                outcome = await self._execution_runtime().record_session_input_intent(
                    request,
                    view_id=str(params.get("view_id") or "default-view"),
                )
                logger.info(
                    "[AgentWebSocketServer] session.input.intent processed: "
                    "session_id=%s intent_id=%s outcome=%s",
                    session_id,
                    intent_id,
                    outcome,
                )
                resp = AgentResponse(
                    request_id=request.request_id,
                    channel_id=request.channel_id,
                    ok=True,
                    payload={
                        "session_id": session_id,
                        "scheduled": outcome == "scheduled",
                        "outcome": outcome,
                    },
                    metadata=request.metadata,
                )
            except Exception as exc:
                logger.warning(
                    "[AgentWebSocketServer] session.input.intent failed closed: "
                    "session_id=%s error=%s",
                    session_id,
                    exc,
                )
                # KVC is an optional optimization; typing must not fail.
                resp = AgentResponse(
                    request_id=request.request_id,
                    channel_id=request.channel_id,
                    ok=True,
                    payload={
                        "session_id": session_id,
                        "scheduled": False,
                        "outcome": "failed",
                    },
                    metadata=request.metadata,
                )

        wire = encode_agent_response_for_wire(resp, response_id=request.request_id)
        async with send_lock:
            await send_wire_payload(ws, wire)

    async def _handle_session_message_continue_queued(
        self, ws: Any, request: AgentRequest, send_lock: asyncio.Lock
    ) -> None:
        params = request.params if isinstance(request.params, dict) else {}
        session_id = str(params.get("session_id") or request.session_id or "").strip()
        service = getattr(self, "_session_message_service", None)
        try:
            if not session_id:
                raise SessionMessagingError("INVALID_ARGUMENT", "session_id is required")
            if service is None:
                raise SessionMessagingError(
                    "HOST_CAPABILITY_UNAVAILABLE", "Session messaging is unavailable"
                )
            payload = await service.continue_queued_for_target(session_id, request.user_id)
            ok = True
        except SessionMessagingError as exc:
            payload = {"code": exc.code, "error": str(exc)}
            ok = False
        response = AgentResponse(
            request_id=request.request_id,
            channel_id=request.channel_id,
            ok=ok,
            payload=payload,
            metadata=request.metadata,
        )
        async with send_lock:
            await send_wire_payload(
                ws, encode_agent_response_for_wire(response, response_id=request.request_id)
            )

    async def _handle_session_detach(self, ws: Any, request: AgentRequest, send_lock: asyncio.Lock) -> None:
        """Release one current view identity without ending its Session."""
        params = request.params if isinstance(request.params, dict) else {}
        participant = getattr(self, "_session_association_participant", None)
        if participant is None:
            ok, payload = False, {"error": "Session associations are not ready", "code": "NOT_READY"}
        else:
            try:
                detached = await participant.detach(
                    channel_id=request.channel_id,
                    session_id=params.get("session_id"),
                    view_id=params.get("view_id"),
                    attachment_id=params.get("attachment_id"),
                )
                ok, payload = True, {
                    "session_id": params["session_id"], "surface_id": params["view_id"],
                    "attachment_id": params["attachment_id"], "detached": detached,
                }
            except ValueError as exc:
                ok, payload = False, {"error": str(exc), "code": "BAD_REQUEST"}
            except LookupError as exc:
                ok, payload = False, {"error": str(exc), "code": "STALE_ATTACHMENT"}
        response = AgentResponse(
            request_id=request.request_id, channel_id=request.channel_id, ok=ok,
            payload=payload, metadata=request.metadata,
        )
        async with send_lock:
            await send_wire_payload(ws, encode_agent_response_for_wire(response, response_id=request.request_id))

    async def _handle_session_switch(self, ws: Any, request: AgentRequest, send_lock: asyncio.Lock) -> None:
        """Translate ``session.switch`` between WebSocket wire and Runtime."""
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
            runtime = self._execution_runtime()
            prepared = None
            commit_context = SessionProvisionCommitContext(
                foreground_scope_id=str(
                    params.get("view_id") or f"ws:{id(ws)}"
                )
            )
            try:
                await runtime.start()
                prepared = await runtime.prepare_session_switch(
                    SessionSwitchInput(
                        channel_id=channel_id,
                        target_session_id=target,
                        previous_session_id=previous_session_id,
                        mode=params.get("mode", "agent.plan"),
                        previous_mode=params.get("previous_mode"),
                        team_hint=bool(params.get("team")),
                    )
                )
                result = await runtime.commit_session_provision(
                    prepared,
                    timing=(
                        SessionProvisionCommitTiming.BEFORE_RESULT_DELIVERY
                    ),
                    context=commit_context,
                )
                resp = AgentResponse(
                    request_id=request.request_id,
                    channel_id=request.channel_id,
                    ok=True,
                    payload={
                        "session_id": result.session_id,
                        "mode": result.mode,
                        "switched": result.switched,
                        "moa_enabled": result.moa_enabled,
                    },
                    metadata=request.metadata,
                )

                wire = encode_agent_response_for_wire(
                    resp,
                    response_id=request.request_id,
                )
                async with send_lock:
                    await send_wire_payload(ws, wire)
            finally:
                primary_error = sys.exception()
                if (
                    prepared is not None
                    and prepared.state is SessionProvisionState.PREPARED
                ):
                    try:
                        await runtime.abort_session_provision(prepared)
                    except asyncio.CancelledError:
                        if primary_error is None:
                            raise
                        logger.warning(
                            "[AgentServer] session.switch abort was cancelled "
                            "while preserving %s",
                            type(primary_error).__name__,
                        )
                    except Exception as abort_exc:  # noqa: BLE001
                        logger.warning(
                            "[AgentServer] session.switch abort failed: %s",
                            abort_exc,
                        )

    async def _handle_session_permission(self, ws: Any, request: AgentRequest, send_lock: asyncio.Lock) -> None:
        """Use the existing per-session control lock and wire response path."""
        from jiuwenswarm.runtime.service import SessionModeSwitchError
        from jiuwenswarm.server.runtime.session.lifecycle import LifecycleError

        try:
            params = request.params or {}
            if not request.session_id or params.get("session_id") != request.session_id:
                raise SessionModeSwitchError("session_id is required", code="BAD_REQUEST")
            async with self._mode_request_lock(request.session_id):
                runtime = self._execution_runtime()
                await runtime.start()
                payload = await runtime.control_session_permission(
                    request, commit=request.req_method == ReqMethod.SESSION_PERMISSION_SET,
                )
            ok = True
        except (SessionModeSwitchError, LifecycleError) as exc:
            ok, payload = False, {"error": str(exc), "code": exc.code}
        except (TypeError, ValueError, RuntimeError) as exc:
            ok, payload = False, {"error": str(exc), "code": "PERMISSION_CONFLICT"}
        response = AgentResponse(
            request_id=request.request_id, channel_id=request.channel_id,
            ok=ok, payload=payload, metadata=request.metadata,
        )
        async with send_lock:
            await send_wire_payload(ws, encode_agent_response_for_wire(response, response_id=request.request_id))

    async def _handle_mode_set(
        self, ws: Any, request: AgentRequest, send_lock: asyncio.Lock,
    ) -> None:
        """Commit a Session's explicit execution mode."""
        await self._answer_mode_request(ws, request, send_lock, commit=True)

    async def _handle_mode_get(
        self, ws: Any, request: AgentRequest, send_lock: asyncio.Lock,
    ) -> None:
        """Read the authoritative mode after an uncertain switch."""
        await self._answer_mode_request(ws, request, send_lock, commit=False)

    async def _answer_mode_request(
        self, ws: Any, request: AgentRequest, send_lock: asyncio.Lock, *, commit: bool,
    ) -> None:
        """Validate one mode request, run it, and send its single response."""
        from jiuwenswarm.runtime.service import SessionModeSwitchError
        from jiuwenswarm.server.runtime.session.lifecycle import LifecycleError
        from jiuwenswarm.server.runtime.session.session_metadata import MODE_SWITCH_CHANNELS

        method = "mode.set" if commit else "mode.get"
        params = request.params if isinstance(request.params, dict) else {}
        session_id = str(request.session_id or "").strip()
        user_id = str(request.user_id or "").strip()
        try:
            if request.channel_id not in MODE_SWITCH_CHANNELS:
                raise SessionModeSwitchError(
                    f"{method} is not available to channel {request.channel_id!r}",
                    code="BAD_REQUEST",
                )
            if not session_id or str(params.get("session_id") or "").strip() != session_id:
                raise SessionModeSwitchError("session_id is required", code="BAD_REQUEST")
            if commit:
                # A switch names the mode it replaces, so a client acting on a
                # stale view gets MODE_CONFLICT instead of overwriting silently.
                expected_mode = params.get("expected_mode")
                if not isinstance(expected_mode, str) or not expected_mode.strip():
                    raise SessionModeSwitchError("expected_mode is required", code="BAD_REQUEST")
                mode = params.get("mode")
                if not isinstance(mode, str):
                    raise SessionModeSwitchError("mode is required", code="BAD_REQUEST")
                async with self._mode_request_lock(session_id):
                    runtime = self._execution_runtime()
                    await runtime.start()
                    from agent_gateway.common.mode_matrix import is_team_plan_mode

                    plan_proof = {}
                    if is_team_plan_mode(mode):
                        plan_proof["recheck_team_plan"] = await runtime.prepare_team_plan_switch(
                            session_id=session_id, target_mode=mode, channel_id=request.channel_id, user_id=user_id,
                        )
                    payload = runtime.switch_session_mode(
                        session_id=session_id,
                        target_mode=mode,
                        expected_mode=expected_mode,
                        channel_id=request.channel_id,
                        user_id=user_id,
                        **plan_proof,
                    )
            else:
                async with self._mode_request_lock(session_id):
                    payload = AgentRuntime.get_session_mode(
                        session_id=session_id,
                        channel_id=request.channel_id,
                        user_id=user_id,
                    )
            ok = True
        except (SessionModeSwitchError, LifecycleError) as exc:
            ok, payload = False, {"error": str(exc), "code": exc.code}
        except Exception as exc:  # noqa: BLE001
            logger.exception("[AgentWebSocketServer] %s failed: session=%s", method, session_id)
            ok, payload = False, {"error": str(exc), "code": "INTERNAL_ERROR"}
        response = AgentResponse(
            request_id=request.request_id,
            channel_id=request.channel_id,
            ok=ok,
            payload=payload,
            metadata=request.metadata,
        )
        async with send_lock:
            await send_wire_payload(ws, encode_agent_response_for_wire(response, response_id=request.request_id))

    def _mode_request_lock(self, session_id: str) -> asyncio.Lock:
        """Serialize mode reads after in-flight writes for one Session."""
        locks = getattr(self, "_mode_request_locks", None)
        if locks is None:
            locks = WeakValueDictionary()
            self._mode_request_locks = locks
        lock = locks.get(session_id)
        if lock is None:
            lock = asyncio.Lock()
            locks[session_id] = lock
        return lock

    async def _find_team_session_ids(self, team_name: str) -> list[str]:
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
            from jiuwenswarm.runtime.checkpointer import ensure_persistent_checkpointer

            await ensure_persistent_checkpointer()
            await self._try_start_heartbeat_runtime()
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

    async def _try_start_heartbeat_runtime(self) -> bool:
        """Best-effort idempotent recovery after checkpointer readiness."""
        if self._heartbeat_runtime.is_available:
            return True
        try:
            await self._heartbeat_runtime.start()
            return True
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "[AgentWebSocketServer] Heartbeat runtime is not ready yet: %s",
                exc,
            )
            return False

    @staticmethod
    def _team_binding_payload(binding: Any) -> dict[str, Any]:
        if hasattr(binding, "to_dict"):
            return binding.to_dict()
        if isinstance(binding, dict):
            return dict(binding)
        return {}

    @staticmethod
    async def _create_team_binding_from_template(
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
        from jiuwenswarm.runtime.session_delete import TEAM_DELETION_GATE
        template_ids = {
            str(item.get("template_id") or "")
            for item in list_team_template_summaries(config_base)
        }
        if template_id not in template_ids:
            raise TeamBindingStoreError("template_id not found", code="NOT_FOUND")

        async with TEAM_DELETION_GATE.mutation_lock(normalized_name):
            TEAM_DELETION_GATE.assert_not_deleting_locked(normalized_name)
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
                binding = await cls._create_team_binding_from_template(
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
        """Forward an existing team binding without creating one from the query."""
        if request.req_method != ReqMethod.CHAT_SEND:
            return None

        params = request.params if isinstance(request.params, dict) else {}
        if not isinstance(request.params, dict):
            request.params = params
        session_id = str(request.session_id or params.get("session_id") or "").strip()
        if not session_id:
            return None

        raw_mode = params.get("mode")
        if is_single_use_evaluation(raw_mode):
            return None
        metadata = get_session_metadata(session_id, cache_bust=True)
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
            has_input = any(params.get(key) for key in ("content", "query", "media_items", "files", "attachments"))
            if has_input and not params.get("attach_only") and not self._is_targeted_expert_chat(request):
                if metadata.get("organization_owner_stopped") is True:
                    from jiuwenswarm.server.runtime.organization_execution import set_owner_stopped
                    from jiuwenswarm.server.runtime.organization_owner_inbox import owner_inbox

                    store = owner_inbox()
                    if await asyncio.to_thread(store.enabled_at, session_id, existing_team_name) is None:
                        await asyncio.to_thread(store.enable, session_id, existing_team_name, 0.0)
                    set_owner_stopped(session_id, False)
            params.setdefault("team_name", existing_team_name)
            template_id = str(metadata.get("team_template_id") or "").strip()
            if template_id:
                params.setdefault("team_template_id", template_id)
            return existing_team_name
        return None

    @staticmethod
    def _is_team_metadata_mode(metadata: dict[str, Any]) -> bool:
        return is_team_mode(metadata.get("mode"))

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
        from jiuwenswarm.server.runtime.team_binding_store import get_team_binding_store
        from jiuwenswarm.server.runtime.team_entity_store import (
            ensure_team_entity_for_binding,
            get_team_entity_store,
        )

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
        from jiuwenswarm.runtime.session_delete import TeamDeletionInProgress
        from jiuwenswarm.server.runtime.team_binding_store import TeamBindingStoreError
        from jiuwenswarm.server.runtime.team_entity_store import TeamEntityStoreError

        params = request.params if isinstance(request.params, dict) else {}
        team_name = str(params.get("team_name") or "")
        template_id = str(params.get("template_id") or "").strip()
        config_base = get_config()
        try:
            binding = await self._create_team_binding_from_template(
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
        except (TeamBindingStoreError, TeamEntityStoreError, TeamDeletionInProgress) as exc:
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
        from jiuwenswarm.runtime.session_delete import TeamDeletionInProgress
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
        except (TeamBindingStoreError, TeamEntityStoreError, TeamDeletionInProgress) as exc:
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
        from jiuwenswarm.runtime.session_delete import TeamDeletionInProgress
        from jiuwenswarm.server.runtime.session.session_metadata import (
            update_session_metadata,
        )
        from jiuwenswarm.server.runtime.team_binding_store import (
            TeamBindingStoreError,
            get_team_binding_store,
        )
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
            from jiuwenswarm.runtime.session_delete import TEAM_DELETION_GATE

            async with TEAM_DELETION_GATE.mutation_lock(team_name):
                TEAM_DELETION_GATE.assert_not_deleting_locked(team_name)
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
        except (TeamBindingStoreError, TeamEntityStoreError, TeamDeletionInProgress) as exc:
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
        """Validate transport input and delegate Team deletion to AgentRuntime."""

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
                result = await self._execution_runtime().delete_team(
                    team_name=team_name,
                    channel_id=request.channel_id,
                )
                payload = {
                    "team_name": result.team_name,
                    "session_ids": list(result.session_ids),
                    "failed_session_ids": list(result.failed_session_ids),
                    "deleted": result.deleted,
                    "recovery_required": result.recovery_required,
                }
                if result.error_message:
                    payload["error"] = result.error_message
                if result.error_code:
                    payload["code"] = result.error_code
                resp = AgentResponse(
                    request_id=request.request_id,
                    channel_id=request.channel_id,
                    ok=result.ok,
                    payload=payload,
                    metadata=request.metadata,
                )
            except Exception as exc:
                logger.exception("[AgentWebSocketServer] Runtime Team delete failed")
                resp = AgentResponse(
                    request_id=request.request_id,
                    channel_id=request.channel_id,
                    ok=False,
                    payload={"error": str(exc), "code": "DELETE_FAILED"},
                    metadata=request.metadata,
                )

        wire = encode_agent_response_for_wire(resp, response_id=request.request_id)
        async with send_lock:
            await send_wire_payload(ws, wire)

    async def _handle_lifecycle_request(self, ws, request, send_lock) -> bool:
        from jiuwenswarm.server.runtime.session import lifecycle as lc
        from jiuwenswarm.server.runtime.session.session_archive import (
            SessionArchiveService,
        )
        method = request.req_method.value if request.req_method else ""
        methods = {
            "session.archive", "session.unarchive", "session.archived.list",
            "session.delete",
            "cron.sessions.delete",
            "project.sessions.archive", "project.sessions.delete_archived",
            "project.lifecycle",
        }
        if method not in methods:
            return False
        service = getattr(self, "_archive_service", None)
        if service is None:
            service = self._archive_service = SessionArchiveService(self._execution_runtime())
        params = request.params if isinstance(request.params, dict) else {}
        # 租户绑定由 dispatch_parsed_request 入口统一处理。
        ok = True
        try:
            if method == "session.archived.list":
                payload = await asyncio.to_thread(service.list_sessions, params)
            elif method == "cron.sessions.delete":
                payload = await service.delete_cron_sessions(
                    params.get("cron_id"), request.channel_id or ""
                )
            elif method.startswith("project.sessions."):
                payload = await service.project_batch(
                    params.get("project_id"), method.rsplit(".", 1)[1], request.channel_id or ""
                )
            elif method == "project.lifecycle" and params.get("events"):
                # Full-directory scan of lifecycle state: keep it off the loop.
                payload = await asyncio.to_thread(lc.events_feed)
            elif method == "project.lifecycle" and params.get("inventory"):
                payload = await asyncio.to_thread(lc.inventory_feed)
            elif method == "project.lifecycle":
                project_id = lc.validate_id(params.get("project_id"))

                def _project_snapshot():
                    # cron 准入闸门会并发打这个分支：读盘必须离开事件循环
                    # （issue #4885，同 events 分支的 to_thread 先例）。
                    # state 只读一次，经 projection(value=) 复用，同一 JSON 不读两遍。
                    from jiuwenswarm.server.runtime.session.project_store import (
                        get_project_by_id,
                    )
                    return lc.state("project", project_id), get_project_by_id(
                        project_id, cache_bust=True
                    )

                value, project = await asyncio.to_thread(_project_snapshot)
                payload = lc.projection("project", project_id, value=value)
                payload["exists"] = project is not None
                # 调度闸门(project_execution_allowed)据此拒隐藏项目:被移除
                # 项目的定时任务不到点触发、不进任务列表。
                payload["hidden"] = bool(project is not None and project.hidden)
                payload["operation"] = value.get("operation")
                if params.get("running_sessions"):
                    # Compatibility shim for Gateways that still run the old
                    # project.remove precheck. New Gateways never send this
                    # parameter, so it is not part of the new removal path.
                    if project is None or project.hidden:
                        payload["has_running_sessions"] = False
                    else:
                        from jiuwenswarm.server.runtime.gateway_adapter.project_adapter import (
                            _project_conversation_state,
                        )

                        def _has_running_sessions() -> bool:
                            return bool(
                                _project_conversation_state(
                                    project_id,
                                    self._execution_runtime(),
                                    ignore_heartbeats=True,
                                )[1]
                            )

                        payload["has_running_sessions"] = await asyncio.to_thread(
                            _has_running_sessions
                        )
            elif method.startswith("session."):
                ids = lc.parse_ids(params, delete=method == "session.delete")
                results = []
                for sid in ids:
                    try:
                        results.append(await service.session(
                            sid,
                            method.split(".")[1],
                            request.channel_id or "",
                        ))
                    except lc.LifecycleError as exc:
                        results.append(dict(session_id=sid, ok=False, code=exc.code, error=str(exc), **exc.details))
                if method == "session.delete" and "session_ids" not in params:
                    ok = results[0]["ok"]
                    # project_id 超出 §5.10.5 单条字段表，但 Gateway 需要
                    # 它发出符合 §5.10.11 契约的 session.deleted 事件。
                    payload = (
                        {
                            "session_id": ids[0],
                            "project_id": results[0].get("project_id", ""),
                            # Deletion is accepted before its background
                            # cleanup; keep the same completion contract as the
                            # batch form so callers can tell the two apart.
                            **{
                                key: results[0][key]
                                for key in ("accepted", "finalizing", "stop_pending")
                                if key in results[0]
                            },
                        }
                        if ok
                        else {
                            key: value for key, value in results[0].items()
                            if key not in {"session_id", "ok"}
                        }
                    )
                else:
                    succeeded = sum(item["ok"] for item in results)
                    payload = dict(succeeded_count=succeeded, failed_count=len(results) - succeeded, results=results)
            # methods 集合已穷尽上面的分支;不再有项目级删除级联,
            # 任何新增方法都必须在这里拿到显式分支。
        except lc.LifecycleError as exc:
            ok, payload = False, dict(code=exc.code, error=str(exc), **exc.details)
        except Exception as exc:
            logger.exception("lifecycle operation failed")
            ok, payload = False, dict(code="INTERNAL_ERROR", error=str(exc))
        resp = AgentResponse(
            request_id=request.request_id,
            channel_id=request.channel_id,
            ok=ok,
            payload=payload,
            metadata=request.metadata,
        )
        async with send_lock:
            await send_wire_payload(ws, encode_agent_response_for_wire(resp, response_id=request.request_id))
        return True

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
        sid = str(session_id or "").strip()
        agent = (
            self._agent_manager.get_agent_for_session_nowait(
                channel_id=channel_id or "default",
                session_id=sid,
            )
            if sid
            else None
        )
        if agent is None:
            agent = self._agent_manager.get_agent_nowait(
                channel_id=channel_id or "default"
            )
        if agent is None:
            return None

        deep_agent = None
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
    def _is_expired_web_permission_answer(request: AgentRequest, error: Exception) -> bool:
        if not isinstance(error, NoControlTargetError) or isinstance(error, AnswerInFlightError):
            return False
        if request.channel_id != "web" or not request.is_stream or request.req_method is not ReqMethod.CHAT_SEND:
            return False
        params = request.params or {}
        answers = params.get("answers")
        if params.get("source") != "permission_interrupt":
            return False
        if not isinstance(answers, list) or len(answers) != 1 or not isinstance(answers[0], dict):
            return False
        card_id = answers[0].get("card_id")
        return (
            isinstance(card_id, str) and 0 < len(card_id.strip()) <= 512
            and card_id == params.get("request_id")
            and resolve_request_runtime_mode(request).canonical_mode in {"agent.work.normal", "agent.code.normal"}
        )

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
                from jiuwenswarm.agents.harness.common.session_ops_service import (
                    restore_session_files,
                )
                restore_result = restore_session_files(session_id=target_sid, turn_index=turn_index)

            # Step 2: Truncate history.json (local file operation)
            # "up_to" direction: keep messages from turn_index onward, summarize the prefix.
            # compact_partial_session handles this correctly (rewind_session only supports
            # the "from" direction — keeping the prefix and truncating the tail).
            if compact and direction == "up_to":
                from jiuwenswarm.agents.harness.common.session_ops_service import (
                    compact_partial_session,
                )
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
                import time as _time
                import uuid as _uuid

                request_id = str(_uuid.uuid4())
                now = _time.time()

                short_text = (
                    f"Summarized {summarized_count} messages from this point."
                    if direction == "from"
                    else f"Summarized {summarized_count} messages up to this point."
                )

                await run_history_io(append_history_record,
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

                await run_history_io(append_history_record,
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
                    await run_history_io(append_history_record,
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
        from jiuwenswarm.agents.harness.common.rails.permissions.permissions_config_rpc import (
            dispatch_permissions_config_request,
            serve_permission_policy,
        )

        policy = await serve_permission_policy(
            request,
            lambda config: self._agent_manager.schedule_permissions_reload(config),
        )
        if policy is not None:
            wire = encode_agent_response_for_wire(policy, response_id=request.request_id)
            async with send_lock:
                await send_wire_payload(ws, wire)
            return
        resp = dispatch_permissions_config_request(request)
        read_only_methods = {
            ReqMethod.PERMISSIONS_TOOLS_GET,
            ReqMethod.PERMISSIONS_RULES_GET,
            ReqMethod.PERMISSIONS_APPROVAL_OVERRIDES_GET,
        }
        if resp.ok and request.req_method not in read_only_methods:
            # Preserve develop's capture time and outer request error handling.
            self._agent_manager.schedule_permissions_reload(get_config())

        wire = encode_agent_response_for_wire(resp, response_id=request.request_id)
        async with send_lock:
            await send_wire_payload(ws, wire)

    async def _handle_a4p_request(
        self,
        ws: Any,
        request: AgentRequest,
        send_lock: asyncio.Lock,
    ) -> None:
        """Handle a4p.* requests forwarded from the Web User Authorizer."""
        from jiuwenswarm.agents.harness.common.a4p.rpc import dispatch_a4p_request

        resp = await dispatch_a4p_request(request)
        wire = encode_agent_response_for_wire(resp, response_id=request.request_id)
        async with send_lock:
            await send_wire_payload(ws, wire)

    async def _handle_history_get(self, ws: Any, request: AgentRequest, send_lock: asyncio.Lock) -> None:
        params = request.params if isinstance(request.params, dict) else {}
        session_id = params.get("session_id")
        page_idx = params.get("page_idx")
        subagent_id = params.get("subagent_id")
        try:
            data = await asyncio.to_thread(
                self.get_conversation_history, session_id=session_id, page_idx=page_idx,
                subagent_id=subagent_id if isinstance(subagent_id, str) else None,
            )
        except HistoryReplayError as exc:
            resp = AgentResponse(
                request_id=request.request_id, channel_id=request.channel_id, ok=False,
                payload={"error": str(exc), "code": exc.code},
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
            # 非流式整页塞进单个 wire 帧（AgentResponse.payload=data），没法像流式那样
            # 按 channel_id 分片流——这里所有通道统一走 _sanitize_history_record_for_wire
            # 把每条 record 裁剪到 16KB + 64KB collapse 之内，保证 wire 帧有界。
            # 流式路径在 _handle_history_get_stream 里按 channel_id 分流（web 走 split，
            # 其他走 sanitize），与此处无关。
            if isinstance(data.get("messages"), list):
                data["messages"] = [
                    _sanitize_history_record_for_wire(record)
                    for record in data["messages"]
                    if isinstance(record, dict)
                ]
            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=True,
                payload=data,
            )
        wire = encode_agent_response_for_wire(resp, response_id=request.request_id)
        async with send_lock:
            await send_wire_payload(ws, wire)

    async def _handle_history_append_record(
        self, ws: Any, request: AgentRequest, send_lock: asyncio.Lock
    ) -> None:
        """Append a supplied history record without creating an Agent turn.

        Cron uses this for terminal failures.  Falling through to the normal
        request path would treat the failure text as chat input and can invoke
        the unavailable model a second time, leaving the frontend with no
        durable record when it reloads the execution session.
        """
        params = request.params if isinstance(request.params, dict) else {}
        session_id = str(params.get("session_id") or request.session_id or "").strip()
        content = params.get("content")
        if (
            not session_id
            or not is_valid_session_id(session_id)
            or content is None
        ):
            wire = self._send_error_response(
                ws, request, send_lock, "session_id and content required", "BAD_REQUEST"
            )
            async with send_lock:
                await send_wire_payload(ws, wire)
            return

        request_id = str(params.get("request_id") or request.request_id or "").strip()
        channel_id = str(params.get("channel_id") or request.channel_id or "").strip()
        role = "assistant" if str(params.get("role") or "assistant") == "assistant" else "user"
        event_type = str(params.get("event_type") or "").strip() or None
        mode = str(params.get("mode") or "").strip() or None
        try:
            timestamp = float(params.get("timestamp") or request.timestamp or 0.0)
        except (TypeError, ValueError):
            timestamp = 0.0
        if timestamp <= 0:
            timestamp = _dt.datetime.now().timestamp()

        try:
            from jiuwenswarm.server.runtime.session.history_events import try_append_platform_history
            from jiuwenswarm.server.runtime.session.session_history_ops import SessionHistoryError

            record_kwargs = dict(
                session_id=session_id,
                request_id=request_id,
                channel_id=channel_id,
                role=role,
                content=content,
                timestamp=timestamp,
                event_type=event_type,
                mode=mode,
                extra={"cron_failure_record": True, "error": str(content)}
                if params.get("cron_failure_record") is True else None,
            )
            handled, append_result = await try_append_platform_history(
                record_kwargs, source="history.append_record",
                idempotency_key=f"history.append_record:{request_id}:{role}",
            )
            if handled:
                if append_result is None:
                    raise SessionHistoryError("INVALID_MESSAGE")
                if append_result.status == "rejected":
                    raise SessionHistoryError("APPEND_REJECTED")
            else:
                await run_history_io(append_history_record, **record_kwargs)
            # Cron 失败补写可能落到尚未有标题的会话（会话分配失败的 run 写
            # 占位会话）。assistant 记录不触发 auto_title，这里按调用方传入
            # 的 title 回填空标题；已有标题（正常 run 的 auto_title）不覆盖。
            title = str(params.get("title") or "").strip()
            if title:
                try:
                    # get_session_metadata 已在模块顶部导入，不再局部重复导入
                    # （redefined-outer-name）；update_session_metadata 沿用本文件
                    # 使用点局部导入的既有风格。
                    from jiuwenswarm.server.runtime.session.session_metadata import (
                        update_session_metadata,
                    )

                    current = get_session_metadata(session_id) or {}
                    if not str(current.get("title") or "").strip():
                        update_session_metadata(
                            session_id=session_id,
                            title=title,
                            touch_last_message_at=False,
                        )
                except Exception as title_exc:  # noqa: BLE001
                    logger.warning(
                        "[AgentWebSocketServer] history.append_record title "
                        "backfill failed: session_id=%s error=%s",
                        session_id,
                        title_exc,
                    )
            # The history writer is asynchronous.  Wait for a FIFO completion
            # marker so a frontend history reload immediately after this RPC
            # observes the newly appended terminal record.
            receipt = enqueue_history_request_completion(
                session_id, request_id, terminal_status="failed"
            )
            if receipt is not None:
                await wait_for_history_receipt(receipt, timeout=5.0)
            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=True,
                payload={"persisted": True, "session_id": session_id},
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "[AgentWebSocketServer] history.append_record failed: session_id=%s error=%s",
                session_id,
                exc,
            )
            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=False,
                payload={"error": str(exc)},
            )
        wire = encode_agent_response_for_wire(resp, response_id=request.request_id)
        async with send_lock:
            await send_wire_payload(ws, wire)


    async def _handle_proactive_tick(self, ws: Any, request: AgentRequest, send_lock: asyncio.Lock) -> None:
        """Soft no-op: proactive recommendation removed; keep gateway cron sync happy."""
        resp = AgentResponse(
            request_id=request.request_id,
            channel_id=request.channel_id,
            ok=True,
            payload={"status": "skipped", "success": False, "reason": "proactive_removed"},
        )
        wire = encode_agent_response_for_wire(resp, response_id=request.request_id)
        async with send_lock:
            await send_wire_payload(ws, wire)

    async def _handle_proactive_feedback(self, ws: Any, request: AgentRequest, send_lock: asyncio.Lock) -> None:
        """Soft no-op: proactive recommendation feedback path removed."""
        resp = AgentResponse(
            request_id=request.request_id,
            channel_id=request.channel_id,
            ok=True,
            payload={"status": "skipped", "reason": "proactive_removed"},
        )
        wire = encode_agent_response_for_wire(resp, response_id=request.request_id)
        async with send_lock:
            await send_wire_payload(ws, wire)

    @staticmethod
    def _organization_stream_key(request: AgentRequest) -> str:
        params = request.params if isinstance(request.params, dict) else {}
        # session_id 的取法三处原本不一致（`request.session_id or "default"` 与
        # `str(request.session_id or "").strip()` 与 `request.session_id or params.get(...)`）：
        # 取消请求只把 session_id 放在 params 里时，注册侧算出的 key 是 `<sid>::organization::<team>`，
        # 取消侧算出的却是 `default::organization::<team>`，查表落空——专家流没被取消，
        # 响应还可能报成功。这里统一成「请求字段优先、params 兜底」。
        session_id = request.session_id or params.get("session_id") or "default"
        team_id = str(params.get("target_team_id") or "").strip()
        return (
            f"{session_id}::organization::{team_id}"
            if AgentWebSocketServer._is_targeted_expert_request(request) else session_id
        )

    @staticmethod
    async def _stop_organization_team(session_id: str, team_id: str) -> None:
        from openjiuwen.core.runner.runner import GLOBAL_RUNNER

        runtime = getattr(GLOBAL_RUNNER, "_team_runtime_manager", None)
        if runtime is not None:
            # stop_team releases the organization's queued wakes and workers,
            # then stops coordination. Durable team/organization data survives.
            await runtime.stop_team(team_name=team_id, session_id=session_id)

    async def _cancel_organization(self, request: AgentRequest) -> AgentResponse:
        """Stop the Owner alone or, for legacy callers, its entire organization."""
        from dataclasses import replace

        from openjiuwen.core.runner.runner import GLOBAL_RUNNER

        from jiuwenswarm.server.runtime.organization_execution import stopping_teams
        from jiuwenswarm.server.runtime.team_organization_history import (
            organization_enabled,
        )

        params = request.params if isinstance(request.params, dict) else {}
        session_id = str(request.session_id or "").strip()
        owner_id = str((get_session_metadata(session_id) or {}).get("team_name") or "").strip()
        target_id = str(params.get("target_team_id") or "").strip()
        owner = self._resolve_team_backend(session_id, owner_id)
        organization_id = getattr(getattr(owner, "org_task_manager", None), "organization_id", None)
        is_owner_target = bool(owner_id and target_id == owner_id)
        is_team_request = is_team_mode(params.get("mode"))
        recovery_error = ""
        if not organization_id and is_owner_target and is_team_request:
            try:
                persisted = await self._load_persisted_organization(session_id, owner_id)
                if persisted is not None:
                    organization_id = persisted[1].organization_id
            except Exception as exc:
                recovery_error = str(exc)
                logger.warning("[AgentWebSocketServer] organization stop membership lookup failed: %s", exc)
        can_cancel_organization = organization_enabled() and is_team_request
        has_owner_binding = is_owner_target and bool(organization_id)
        intent = str(params.get("intent") or "cancel")
        owner_only = params.get("organization_owner_stop") is True
        success = can_cancel_organization and has_owner_binding and intent == "cancel"
        cancelled = []
        owner_was_stopped = False
        inbox_was_enabled = None
        if success:
            if owner_only:
                from jiuwenswarm.server.runtime.organization_execution import owner_is_stopped, set_owner_stopped

                owner_was_stopped = owner_is_stopped(session_id)
                from jiuwenswarm.server.runtime.organization_owner_inbox import owner_inbox

                store = owner_inbox()
                inbox_was_enabled = await asyncio.to_thread(store.enabled_at, session_id, owner_id)
                await asyncio.to_thread(store.enable, session_id, owner_id)
                set_owner_stopped(session_id, True)
            runtime = getattr(GLOBAL_RUNNER, "_team_runtime_manager", None)
            team_ids = {owner_id}
            if runtime is not None and not owner_only:
                for entry in await runtime.pool.teams_for_session(session_id):
                    backend = getattr(entry.agent, "team_backend", None)
                    org_id = getattr(getattr(backend, "org_task_manager", None), "organization_id", None)
                    if org_id == organization_id and getattr(backend, "is_leader", True):
                        team_ids.add(entry.team_name)
            async with stopping_teams(session_id, team_ids) as cancelled:
                owner_params = {
                    key: value for key, value in params.items()
                    if key not in {"target_team_id", "organization_stop", "organization_owner_stop"}
                }
                owner_params["intent"] = "cancel"
                owner_request = replace(request, params=owner_params)
                try:
                    owner_response = await self._execution_runtime().cancel_request(owner_request, allow_create=False)
                    success = bool(success and owner_response.ok)
                    if not success:
                        recovery_error = "Owner execution could not be cancelled"
                except Exception as exc:
                    success = False
                    recovery_error = str(exc) or "Owner execution cancellation failed"
                    logger.warning("[AgentWebSocketServer] organization Owner cancellation failed: %s", exc)
                finally:
                    for team_id in team_ids:
                        try:
                            await self._stop_organization_team(session_id, team_id)
                        except Exception as exc:
                            if not owner_only:
                                raise
                            success = False
                            recovery_error = str(exc) or "Owner runtime could not be stopped"
                            logger.warning("[AgentWebSocketServer] organization Owner stop failed: %s", exc)
            if owner_only and not success:
                set_owner_stopped(session_id, owner_was_stopped)
                if inbox_was_enabled is None:
                    await asyncio.to_thread(store.disable, session_id, owner_id)
        return AgentResponse(
            request_id=request.request_id, channel_id=request.channel_id, ok=success,
            payload={
                "event_type": "chat.interrupt_result", "session_id": session_id,
                "team_id": owner_id, "source": "org_owner_stop" if owner_only else "org_stop", "intent": "cancel",
                "success": success, "has_active_task": False, "cancelled_requests": cancelled,
                **({"organization_owner_stopped": True} if owner_only and success else {}),
                **(
                    {"error": recovery_error or "organization stop requires its Owner in Team mode"}
                    if not success else {}
                ),
            },
        )

    async def _cancel_targeted_expert(self, request: AgentRequest) -> AgentResponse:
        """Cancel only a same-organization expert stream, never the owner turn."""
        params = request.params if isinstance(request.params, dict) else {}
        session_id = str(request.session_id or params.get("session_id") or "").strip()
        team_id = str(params.get("target_team_id") or "").strip()
        owner_id = str((get_session_metadata(session_id) or {}).get("team_name") or "")
        owner = self._resolve_team_backend(session_id, owner_id)
        target = self._resolve_team_backend(session_id, team_id)
        owner_org = getattr(getattr(owner, "org_task_manager", None), "organization_id", None)
        target_org = getattr(getattr(target, "org_task_manager", None), "organization_id", None)
        recovery_error = ""
        is_expert_target = bool(owner_id and team_id != owner_id)
        valid_target = is_team_mode(params.get("mode")) and is_expert_target
        needs_recovery = not owner_org or not target_org
        if needs_recovery and valid_target:
            try:
                # Resolve each missing side separately; never replace a known
                # live binding with the other Team's persisted organization.
                if not owner_org:
                    persisted_owner = await self._load_persisted_organization(session_id, owner_id)
                    if persisted_owner is not None:
                        owner_org = persisted_owner[1].organization_id
                if not target_org:
                    persisted_target = await self._load_persisted_organization(session_id, team_id)
                    if persisted_target is not None:
                        target_org = persisted_target[1].organization_id
            except Exception as exc:
                recovery_error = str(exc)
                logger.warning("[AgentWebSocketServer] expert stop membership lookup failed: %s", exc)
        intent = str(params.get("intent") or "cancel")
        same_organization = bool(owner_org and owner_org == target_org)
        success = valid_target and same_organization and intent == "cancel"
        cancelled_requests = []
        cancelled = []
        if success:
            from jiuwenswarm.server.runtime.organization_execution import stopping_teams

            stream_tasks = getattr(self, "_session_stream_tasks", {})
            streams = list(stream_tasks.get(self._organization_stream_key(request), {}).items())
            # Registry cancellation removes stream bookkeeping in finally. Capture
            # direct request identities first so reconnecting clients receive the
            # explicit terminal on their current connection after the stop.
            expert_requests = getattr(self, "_expert_stream_requests", {})
            for task, _ in streams:
                if task.done():
                    continue
                active_request = expert_requests.get(task)
                if active_request is not None:
                    cancelled_requests.append(active_request)
            async with stopping_teams(session_id, {team_id}) as cancelled:
                await self._stop_organization_team(session_id, team_id)
            tasks = []
            for task, stop in streams:
                if not task.done():
                    stop.set()
                    task.cancel()
                    tasks.append(task)
            if tasks:
                await asyncio.gather(*tasks, return_exceptions=True)
            for active_request in cancelled_requests:
                await self.send_push({
                    "request_id": active_request.request_id,
                    "channel_id": request.channel_id,
                    "session_id": session_id,
                    "payload": {
                        "event_type": "chat.processing_status", "session_id": session_id,
                        "team_id": team_id, "source": "org_expert_direct",
                        "request_id": active_request.request_id, "is_processing": False,
                        "is_complete": True,
                    },
                    "metadata": request.metadata,
                })
        cancelled_request_ids = {item.request_id for item in cancelled_requests}
        cancelled_request_ids.update(item["request_id"] for item in cancelled)
        # owner 未知时给明确原因：这是「拒绝定向取消」而不是「目标不合法」，客户端据此
        # 可以提示会话尚未就绪，而不是重试一次取消（重试仍会被拒）。
        if owner_id:
            failure_reason = recovery_error or "expert target is invalid or intent is unsupported"
        else:
            failure_reason = (
                "session metadata has no team_name (owner unknown); "
                "refused to fall back to a session-level cancel"
            )
        return AgentResponse(
            request_id=request.request_id,
            channel_id=request.channel_id,
            ok=success,
            payload={
                "event_type": "chat.interrupt_result",
                "success": success,
                "team_id": team_id,
                "source": "org_expert_direct",
                "cancelled_request_ids": sorted(cancelled_request_ids),
                **({"error": failure_reason} if not success else {}),
            },
        )

    @staticmethod
    def _is_targeted_expert_chat(request: AgentRequest) -> bool:
        """Return whether chat.send explicitly targets a non-owner Team."""
        if request.req_method != ReqMethod.CHAT_SEND:
            return False
        return AgentWebSocketServer._is_targeted_expert_request(request)

    @staticmethod
    def _team_target_and_owner(request: AgentRequest) -> tuple[str, str] | None:
        """取 ``(target_team_id, owner_team_id)``；非 team 模式或没给 target 时返回 None。

        下面两个判定的公共部分：只说「这个请求有没有形成一个合法的 team 目标」，
        至于 owner 该不该参与比较、怎么兜底，由调用方按各自语义决定。
        """
        params = request.params if isinstance(request.params, dict) else {}
        if not is_team_mode(params.get("mode")):
            return None
        team_id = str(params.get("target_team_id") or "").strip()
        if not team_id:
            return None
        session_id = str(request.session_id or params.get("session_id") or "").strip()
        owner_team_id = str(
            (get_session_metadata(session_id) or {}).get("team_name") or ""
        ).strip()
        return team_id, owner_team_id

    @staticmethod
    def _is_targeted_expert_request(request: AgentRequest) -> bool:
        """Recognize a Team target only when the durable owner is known."""
        if request.req_method not in (ReqMethod.CHAT_SEND, ReqMethod.CHAT_CANCEL):
            return False
        pair = AgentWebSocketServer._team_target_and_owner(request)
        if pair is None:
            return False
        team_id, owner_team_id = pair
        return bool(owner_team_id and team_id != owner_team_id)

    @staticmethod
    def _is_targeted_expert_cancel_request(request: AgentRequest) -> bool:
        """CHAT_CANCEL 专用：owner 未知时也按「定向」处理，不降级为会话级取消。

        与 `_is_targeted_expert_request` 的唯一差异是**兜底方向**：那边要求 owner 已知
        且与被取消的 team 不同（用于 chat.send 路由，owner 未知就按普通会话走），这边
        owner 未知时保守判为定向——交给 `_cancel_targeted_expert` 明确报错，而不是回落
        `cancel_request(...)` 的会话级取消，把 owner 团队正在跑的 turn 一起取消
        （违反同一次提交里 `_cancel_targeted_expert` 文档写明的 "never the owner turn"）。
        """
        if request.req_method != ReqMethod.CHAT_CANCEL:
            return False
        pair = AgentWebSocketServer._team_target_and_owner(request)
        if pair is None:
            return False
        team_id, owner_team_id = pair
        return not owner_team_id or team_id != owner_team_id

    def _expert_request_snapshot(self, session_id: str) -> list[dict[str, str]]:
        return [
            {"team_id": str(request.params["target_team_id"]), "request_id": request.request_id}
            for task, request in getattr(self, "_expert_stream_requests", {}).items()
            if not task.done() and request.session_id == session_id
        ]

    async def _stop_expert_streams(self) -> None:
        requests = getattr(self, "_expert_stream_requests", {})
        tasks = [task for task in requests if not task.done() and task is not asyncio.current_task()]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        requests.clear()

    async def _targeted_expert_runtime_stream(self, request: AgentRequest) -> Any:
        """Adapt organization output to the existing Runtime wire/keepalive path."""
        stream = self._targeted_expert_response_stream(request)
        try:
            async for chunk in stream:
                yield RuntimeEvent.from_agent_message(
                    chunk,
                    request_id=request.request_id,
                    channel_id=request.channel_id or "default",
                    session_id=request.session_id,
                )
        finally:
            await stream.aclose()

    async def _targeted_expert_response_stream(self, request: AgentRequest) -> Any:
        """Run one selected expert as a normal cancellable AgentServer stream."""
        from jiuwenswarm.server.runtime.team_organization_history import (
            organization_enabled,
        )
        params = request.params if isinstance(request.params, dict) else {}
        session_id = str(request.session_id or "").strip()
        team_id = str(params.get("target_team_id") or "").strip()
        channel_id = request.channel_id or "default"

        def _chunk(payload: dict[str, Any], *, complete: bool = False) -> AgentResponseChunk:
            return AgentResponseChunk(
                request_id=request.request_id,
                channel_id=channel_id,
                payload=payload,
                is_complete=complete,
            )

        error = ""
        error_code = ""
        owner_team_id = ""
        if session_id:
            owner_team_id = str(
                (get_session_metadata(session_id) or {}).get("team_name") or ""
            ).strip()
        owner_backend = self._resolve_team_backend(session_id, owner_team_id)
        target_backend = self._resolve_team_backend(session_id, team_id)
        owner_org_id = str(
            getattr(getattr(owner_backend, "org_task_manager", None), "organization_id", None)
            or ""
        ).strip()
        target_org_id = str(
            getattr(getattr(target_backend, "org_task_manager", None), "organization_id", None)
            or ""
        ).strip()
        has_team_target = bool(session_id and team_id)
        has_organization_binding = bool(owner_org_id and target_org_id)
        needs_recovery = target_backend is None or not has_organization_binding
        from jiuwenswarm.server.runtime.organization_packages import (
            team_package_availability,
        )

        availability = team_package_availability(team_id) if has_team_target else {}
        if not organization_enabled():
            error = "Team Organization is disabled"
        elif availability.get("available") is False:
            error = "The expert AgentGroup is uninstalled or unavailable; reinstall it to resume this Team."
            error_code = availability["unavailable_reason"]
        elif has_team_target and needs_recovery:
            try:
                persisted = await self._load_persisted_organization(session_id, team_id)
                if persisted is None:
                    error = "target expert team does not belong to the owner's organization"
                else:
                    from jiuwenswarm.agents.harness.team.expert_org.launcher import (
                        JiuwenExpertTeamLauncher,
                    )

                    db, organization = persisted
                    owner_org_id = organization.organization_id
                    target_backend = await JiuwenExpertTeamLauncher().restore(
                        team_id=team_id, session_id=session_id, organization=organization,
                        db=db, channel_id=channel_id,
                    )
                    target_org_id = str(
                        getattr(getattr(target_backend, "org_task_manager", None), "organization_id", None) or ""
                    )
            except Exception as exc:
                logger.exception(
                    "[AgentWebSocketServer] expert recovery failed: session=%s team=%s",
                    session_id,
                    team_id,
                )
                error = f"target expert team could not be restored: {exc}"
                error_code = str(getattr(exc, "code", ""))
        if not error and (not session_id or target_backend is None):
            error = "target expert team is not bound to this session"
        elif not error and (not owner_org_id or target_org_id != owner_org_id):
            error = "target expert team does not belong to the owner's organization"
        precheck_failed = bool(error)

        succeeded = False
        if not error:
            from jiuwenswarm.agents.harness.common.rails.permissions.root_context import (
                HOST_USER_ORIGIN_EXTERNAL,
                HOST_USER_ORIGIN_INTERNAL,
            )
            from jiuwenswarm.agents.harness.team.expert_org.launcher import (
                JiuwenExpertTeamLauncher,
            )
            from jiuwenswarm.server.runtime.agent_adapter.interface import (
                is_external_user_authored_dispatch,
            )

            query = _request_query_text(request)
            append_history_record(
                session_id=session_id,
                request_id=request.request_id,
                channel_id=channel_id,
                role="user",
                content=query,
                timestamp=time.time(),
                extra={
                    "team_id": team_id,
                    "team_name": team_id,
                    "source": "org_expert_direct",
                },
                channel_metadata=request.metadata,
                mode="team",
            )
            succeeded = await JiuwenExpertTeamLauncher().run_organization_turn(
                team_id,
                session_id,
                {
                    "query": query,
                    **{key: params[key] for key in ("media_items", "files") if key in params},
                },
                source="org_expert_direct",
                channel_id=channel_id,
                request_id=request.request_id,
                origin_kind=(
                    HOST_USER_ORIGIN_EXTERNAL
                    if is_external_user_authored_dispatch(
                        params, channel_id=channel_id, request_method=request.req_method, metadata=request.metadata,
                    )
                    else HOST_USER_ORIGIN_INTERNAL
                ),
            )
            if not succeeded:
                error = "target expert team is unavailable or busy"

        if error:
            # Precheck only: turn-time skips are logged in ExpertTeamLauncher.
            if precheck_failed:
                logger.warning(
                    "[AgentWebSocketServer] targeted expert chat denied session=%s "
                    "owner_team=%s target_team=%s owner_org=%s target_org=%s error=%s",
                    session_id,
                    owner_team_id,
                    team_id,
                    owner_org_id,
                    target_org_id,
                    error,
                )
            error_payload = {
                "event_type": "chat.error",
                "error": error,
                **({"code": error_code} if error_code else {}),
                "team_id": team_id,
                "team_name": team_id,
                "source": "org_expert_direct",
            }
            if not precheck_failed:
                # The stream owns direct-turn errors; persist the same payload
                # without also pushing a duplicate event through the launcher.
                append_history_record(
                    session_id=session_id,
                    request_id=request.request_id,
                    channel_id=channel_id,
                    role="assistant",
                    event_type="chat.error",
                    content=error,
                    timestamp=time.time(),
                    extra=error_payload,
                    mode="team",
                )
            yield _chunk(error_payload)
        yield _chunk(
            {
                "event_type": "chat.processing_status",
                "is_processing": False,
                "team_id": team_id,
                "team_name": team_id,
                "source": "org_expert_direct",
                "success": succeeded,
            },
            complete=True,
        )

    async def _handle_team_snapshot(self, ws: Any, request: AgentRequest, send_lock: asyncio.Lock) -> None:
        from jiuwenswarm.agents.harness.team import get_team_manager
        from jiuwenswarm.agents.harness.team.handlers.team_monitor_handler import (
            TeamMonitorHandler,
        )

        params = request.params if isinstance(request.params, dict) else {}
        session_id = str(params.get("session_id") or request.session_id or "").strip()
        channel_id = request.channel_id or "web"
        empty_payload = {"members": [], "departed_members": [], "tasks": [], "team_id": None}

        # ``team_name`` 显式指定了要看的 team（team 选择器切 team 时就是这么调的）。
        requested_team_name = str(params.get("team_name") or "").strip()

        team_manager = get_team_manager(channel_id)
        monitor_handler = team_manager.get_monitor_handler(session_id) if session_id else None

        # TeamManager 的 monitor 表按 session_id 索引，一个 session 只保住最后一个
        # monitor；而 TeamRuntimePool 允许一个 session 同时挂多个 team（专家团就是
        # 每个 team 一条 `org-expert-*` 记录）。此时 session 级的 live 快照属于
        # *另一个* team，直接返回会把别队的成员/任务画到当前选中的 team 上。
        monitor_team = monitor_handler.team_id if monitor_handler is not None else None
        live_matches_request = (
            monitor_handler is not None
            and monitor_handler.is_running
            and (not requested_team_name or monitor_team == requested_team_name)
        )

        snapshot: dict[str, Any] | None = None
        source = "empty"
        runtime_available: bool | None = True if live_matches_request else None
        if live_matches_request:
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

        # Resolve one exact identity for the runtime probe and DB fallback.
        # A session monitor may belong to another Team; a replacement worker
        # may have none. Probe only when the matching live board is missing.
        snapshot_team_name = requested_team_name
        if not snapshot_team_name and session_id:
            snapshot_team_name = str(team_manager.get_active_team_name(session_id) or "").strip()
            if not snapshot_team_name:
                snapshot_team_name = str(
                    (get_session_metadata(session_id) or {}).get("team_name") or ""
                ).strip()
        if snapshot is None and snapshot_team_name and session_id:
            try:
                from openjiuwen.core.runner.runner import GLOBAL_RUNNER

                scoped_monitor = await GLOBAL_RUNNER.get_agent_team_monitor(
                    team_name=snapshot_team_name,
                    session_id=session_id,
                )
                runtime_available = scoped_monitor is not None
                if scoped_monitor is None:
                    snapshot_getter = getattr(team_manager, "get_runtime_team_snapshot", None)
                    pending = snapshot_getter().get(session_id, {}) if callable(snapshot_getter) else {}
                    if (
                        str(pending.get("team_name") or "").strip() == snapshot_team_name.strip()
                        and pending.get("state") == "pending"
                    ):
                        # An admitted Team is still preparing its monitor.
                        runtime_available = None
                if scoped_monitor is not None:
                    scoped_snapshot = await TeamMonitorHandler(
                        scoped_monitor, session_id
                    ).get_team_snapshot()
                    if scoped_snapshot is not None:
                        snapshot = scoped_snapshot
                        source = "live-scoped"
            except Exception as e:
                logger.warning(
                    "[AgentWebSocketServer] team.snapshot (scoped live) failed: "
                    "session_id=%s team_name=%s error=%s",
                    session_id,
                    snapshot_team_name,
                    e,
                )

        # History restore often hits this RPC after the monitor has stopped, OR
        # while a live handler is still registered but already returns a truthy
        # empty board ({tasks: [], members: [], team_id: ...}). `if not snapshot`
        # alone would skip DB in that case and leave the frontend with no
        # title/content. Fall back whenever live has no tasks.
        needs_db = snapshot is None or not _snapshot_tasks(snapshot)
        if needs_db and session_id:
            team_name = snapshot_team_name
            if team_name:
                try:
                    db_snapshot = await TeamMonitorHandler.get_team_snapshot_from_db(
                        session_id, team_name
                    )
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

        # A replacement worker can read the old DB's busy/running rows without
        # having restored any TeamAgent. Do not mutate those historical rows or
        # infer completion from a ready worker. Expose the independent runtime
        # probe and whether unfinished work needs an explicit recovery action.
        unfinished = any(
            isinstance(task, dict)
            and task.get("status")
            and task["status"] not in {"completed", "cancelled", "failed"}
            for task in _snapshot_tasks(snapshot)
        )
        recovery_required = (
            False if runtime_available else (
                None if runtime_available is None or snapshot is None else unfinished
            )
        )
        payload = {
            **(snapshot or empty_payload),
            "members_source": source if snapshot is not None else "empty",
            "members_live": source in {"live", "live-scoped"},
            "runtime_available": runtime_available,
            "recovery_required": recovery_required,
        }

        members = payload.get("members") if isinstance(payload, dict) else []
        tasks = _snapshot_tasks(payload if isinstance(payload, dict) else None)
        logger.info(
            "[AgentWebSocketServer] team.snapshot session_id=%s source=%s "
            "tasks_count=%s members_count=%s runtime_available=%s recovery_required=%s",
            session_id or "-",
            source if snapshot is not None else "empty",
            len(tasks),
            len(members) if isinstance(members, list) else 0,
            runtime_available,
            recovery_required,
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

    async def _team_list_entries(self, session_id: str, channel_id: str) -> list[dict[str, Any]]:
        """Collect every team that currently belongs to ``session_id``.

        Two sources are merged because a session can hold several teams, and
        they do not live in the same registry:

        * the Runner-owned ``TeamRuntimePool`` — the multi-team object pool,
          keyed by ``team_name``, entries bound to ``current_session_id``;
        * ``TeamManager``'s per-session markers (``_active_team_names`` /
          ``_pending_team_names``) plus session metadata ``team_name``, which
          cover sessions whose runtime has not been pooled yet (or is already
          torn down but still resumable).

        Later sources only fill gaps, so a pooled entry keeps its live state.
        """
        from jiuwenswarm.agents.harness.team import get_team_manager

        entries: dict[str, dict[str, Any]] = {}

        def _upsert(team_name: str, *, state: str, **extra: Any) -> None:
            team_name = str(team_name or "").strip()
            if not team_name:
                return
            existing = entries.get(team_name)
            if existing is None:
                entries[team_name] = {
                    "team_id": team_name,
                    "team_name": team_name,
                    "display_name": None,
                    "state": state,
                    "leader_id": None,
                    "organization_id": None,
                    "is_leader": True,
                    "capabilities": [],
                    "agent_group_name": None,
                    "source": extra.get("source") or "runtime",
                }
                existing = entries[team_name]
            for key, value in extra.items():
                if value is not None and existing.get(key) in (None, [], ""):
                    existing[key] = value
            # A live pool entry outranks a local marker, and running outranks
            # paused; never downgrade the state we already recorded.
            if state == "running" or existing.get("state") in (None, ""):
                existing["state"] = state

        runner_pool = None
        try:
            from openjiuwen.core.runner.runner import GLOBAL_RUNNER

            runtime_mgr = getattr(GLOBAL_RUNNER, "_team_runtime_manager", None)
            runner_pool = getattr(runtime_mgr, "pool", None)
        except Exception as e:
            logger.warning("[AgentWebSocketServer] team.list pool lookup failed: %s", e)

        if runner_pool is not None and session_id:
            try:
                for active in await runner_pool.teams_for_session(session_id):
                    backend = getattr(active.agent, "team_backend", None)
                    if backend is not None and not getattr(backend, "is_leader", True):
                        # Only leader-backed teams are addressable as a unit.
                        continue
                    spec_metadata = dict(
                        getattr(getattr(active.agent, "spec", None), "metadata", None)
                        or {}
                    )
                    organization_id = getattr(
                        getattr(backend, "org_task_manager", None), "organization_id", None
                    )
                    _upsert(
                        active.team_name,
                        state=getattr(getattr(active, "state", None), "value", None) or "running",
                        display_name=(
                            spec_metadata.get("display_name")
                            or getattr(getattr(active.agent, "card", None), "name", None)
                        ),
                        leader_id=getattr(backend, "leader_member_name", None),
                        organization_id=organization_id,
                        agent_group_name=spec_metadata.get("agent_group_name"),
                        team_group_identity=spec_metadata.get("team_group_identity"),
                        source="pool",
                    )
            except Exception as e:
                logger.warning(
                    "[AgentWebSocketServer] team.list pool read failed: session_id=%s error=%s",
                    session_id,
                    e,
                )

        team_manager = get_team_manager(channel_id)
        owner_team_name = ""
        live_team_name = ""
        if session_id:
            session_info = team_manager.get_runtime_team_snapshot().get(session_id)
            if session_info:
                live_team_name = str(session_info.get("team_name") or "").strip()
                _upsert(
                    live_team_name,
                    state="running" if session_info.get("state") == "active" else "pending",
                    source="manager",
                )

            active_name = team_manager.get_active_team_name(session_id)
            if active_name:
                _upsert(active_name, state="running", source="manager")
            pending_name = vars(team_manager).get("_pending_team_names", {}).get(session_id)
            if pending_name:
                _upsert(pending_name, state="pending", source="manager")

            metadata = get_session_metadata(session_id) or {}
            metadata_team_name = str(metadata.get("team_name") or "").strip()
            owner_team_name = metadata_team_name or live_team_name
            if owner_team_name:
                _upsert(
                    owner_team_name,
                    state="configured",
                    agent_group_name=metadata.get("agent_group_name"),
                    source="metadata",
                )
                owner = entries[owner_team_name]
                group_name = str(owner.get("agent_group_name") or "").strip()
                if group_name:
                    from jiuwenswarm.server.runtime.extension_package_manager import (
                        normalize_agent_group_display_identity,
                    )

                    # Restore display metadata only for this session's bound Team.
                    identity = normalize_agent_group_display_identity(
                        owner.get("team_group_identity"), binding_name=group_name,
                    )
                    if identity is None and group_name == str(metadata.get("agent_group_name") or "").strip():
                        identity = normalize_agent_group_display_identity(
                            metadata.get("team_group_identity"), binding_name=group_name,
                        )
                    if identity is not None:
                        owner["team_group_identity"] = identity
                    else:
                        owner.pop("team_group_identity", None)

        from jiuwenswarm.server.runtime.team_organization_history import (
            organization_enabled,
        )

        try:
            persisted = await self._load_persisted_organization(session_id) if organization_enabled() else None
        except Exception:
            persisted = None
            logger.exception("[AgentWebSocketServer] historical team.list failed: session_id=%s", session_id)

        if persisted is not None:
            db, organization = persisted
            # Membership is authoritative; optional labels must never remove a Team.
            for leader in organization.leaders:
                _upsert(
                    leader.team_id,
                    state="configured",
                    leader_id=leader.leader_id,
                    organization_id=organization.organization_id,
                    capabilities=list(leader.capabilities or []),
                    source="database",
                )
            try:
                from jiuwenswarm.server.runtime.team_organization_identity_store import (
                    load_organization_team_identity,
                )
            except ImportError:
                load_organization_team_identity = None
                logger.warning("[AgentWebSocketServer] historical Team identity loader unavailable", exc_info=True)

            for leader in organization.leaders:
                team = None
                identity = {}
                try:
                    team = await db.team.get_team(leader.team_id)
                except Exception:
                    logger.warning(
                        "[AgentWebSocketServer] historical Team details unavailable: session=%s team=%s",
                        session_id, leader.team_id, exc_info=True,
                    )
                try:
                    if load_organization_team_identity is not None:
                        identity = load_organization_team_identity(leader.team_id)
                except Exception:
                    logger.warning(
                        "[AgentWebSocketServer] historical Team identity unavailable: session=%s team=%s",
                        session_id, leader.team_id, exc_info=True,
                    )
                try:
                    _upsert(
                        leader.team_id,
                        state="configured",
                        display_name=getattr(team, "display_name", None) or identity.get("display_name"),
                        agent_group_name=identity.get("agent_group_name"),
                    )
                except Exception:
                    logger.warning(
                        "[AgentWebSocketServer] historical Team labels unavailable: session=%s team=%s",
                        session_id, leader.team_id, exc_info=True,
                    )

        # ``team_name`` reaches session metadata only when the team runtime
        # becomes ready (sync_team_identity_metadata). During the first-turn
        # assembly window the session's own team is already listed via the
        # TeamManager markers above; without the live-binding fallback every
        # team would answer is_owner=false and the Web conversation view would
        # flip to the empty team panel until the next poll. Metadata stays
        # authoritative once it has been persisted.
        owner_team_name = metadata_team_name or live_team_name
        try:
            from jiuwenswarm.server.runtime.group_service import group_organization_teams

            for item in group_organization_teams(session_id):
                _upsert(str(item.get("team_id") or ""), state="paused", source="group")
        except Exception:
            logger.debug(
                "[AgentWebSocketServer] group organization teams skipped session_id=%s",
                session_id,
                exc_info=True,
            )
        group_owner_ids = _group_organization_owner_team_ids(session_id)
        for entry in entries.values():
            entry["is_owner"] = (
                entry["team_id"] in group_owner_ids
                if group_owner_ids
                else bool(
                    owner_team_name
                    and entry["team_id"] == owner_team_name
                )
            )
            if not entry.get("organization_id"):
                org_id = self._lookup_session_org_binding(session_id, entry["team_id"])
                if org_id:
                    entry["organization_id"] = org_id

        if organization_enabled():
            from jiuwenswarm.server.runtime.organization_packages import (
                team_package_availability,
            )
            from jiuwenswarm.server.runtime.organization_team_models import load_team_model

            for entry in entries.values():
                if entry.get("organization_id") or entry.get("source") == "database":
                    entry.update(team_package_availability(entry["team_id"], entry.get("agent_group_name") or ""))
                if not entry.get("organization_id") or entry.get("is_owner"):
                    continue
                try:
                    selection = load_team_model(entry["team_id"], session_id)
                    if selection is not None:
                        entry["execution_model_name"] = selection.model_name
                        entry["execution_model_selection"] = selection.selection.model_dump(exclude_none=True)
                except (ValueError, OSError):
                    logger.warning("Cannot read expert Team model for %s", entry["team_id"], exc_info=True)
        return list(entries.values())

    async def _load_persisted_organization(
        self, session_id: str, team_id: str = ""
    ) -> tuple[Any, Any] | None:
        from jiuwenswarm.server.runtime.team_organization_history import (
            load_persisted_organization,
            organization_enabled,
        )

        if not organization_enabled():
            return None

        metadata = (get_session_metadata(session_id) or {}) if session_id else {}
        owner_team_id = str(metadata.get("team_name") or "").strip()
        owner_backend = self._resolve_team_backend(session_id, owner_team_id)
        return await load_persisted_organization(
            session_id, team_id, db=getattr(owner_backend, "db", None)
        )

    @staticmethod
    def _lookup_session_org_binding(session_id: str, team_id: str) -> str | None:
        """Best-effort organization id for a team, read off its live backend."""
        if not session_id or not team_id:
            return None
        try:
            from openjiuwen.core.runner.runner import GLOBAL_RUNNER

            runtime_mgr = getattr(GLOBAL_RUNNER, "_team_runtime_manager", None)
            pool = getattr(runtime_mgr, "pool", None)
            teams = getattr(pool, "_teams", None)
            if not isinstance(teams, dict):
                return None
            active = teams.get(team_id)
            if active is None or getattr(active, "current_session_id", None) != session_id:
                return None
            backend = getattr(active.agent, "team_backend", None)
            organization_id = getattr(
                getattr(backend, "org_task_manager", None), "organization_id", None
            )
            return str(organization_id) if organization_id else None
        except Exception:
            return None

    @staticmethod
    def _organization_request_snapshot(session_id: str) -> list[dict[str, str]]:
        from jiuwenswarm.server.runtime.organization_execution import active_turns

        return active_turns(session_id)

    async def _handle_team_list(self, ws: Any, request: AgentRequest, send_lock: asyncio.Lock) -> None:
        """List the teams belonging to one session, for the team selector."""
        params = request.params if isinstance(request.params, dict) else {}
        session_id = str(params.get("session_id") or request.session_id or "").strip()
        channel_id = request.channel_id or "web"

        teams: list[dict[str, Any]] = []
        try:
            if session_id:
                teams = await self._team_list_entries(session_id, channel_id)
        except Exception as e:
            logger.warning(
                "[AgentWebSocketServer] team.list failed: session_id=%s error=%s", session_id, e
            )

        default_team_id = None
        if teams:
            default_team_id = next(
                (t["team_id"] for t in teams if t.get("is_owner")),
                next((t["team_id"] for t in teams if t.get("state") == "running"), teams[0]["team_id"]),
            )
        logger.info(
            "[AgentWebSocketServer] team.list session_id=%s teams_count=%s", session_id or "-", len(teams)
        )

        resp = AgentResponse(
            request_id=request.request_id,
            channel_id=channel_id,
            ok=True,
            payload={
                "session_id": session_id, "teams": teams, "default_team_id": default_team_id,
                "expert_requests": self._expert_request_snapshot(session_id),
                "organization_requests": self._organization_request_snapshot(session_id),
                "organization_owner_stopped": (get_session_metadata(session_id) or {}).get(
                    "organization_owner_stopped", False,
                ),
            },
        )
        wire = encode_agent_response_for_wire(resp, response_id=request.request_id)
        async with send_lock:
            await send_wire_payload(ws, wire)

    async def _handle_org_snapshot(self, ws: Any, request: AgentRequest, send_lock: asyncio.Lock) -> None:
        """Return organization + task-pool state for the right-hand info box.

        Resolve the live Team binding first, then durable membership anchored
        to the session's owner. A caller-supplied ``organization_id`` is only
        a consistency check and never selects the organization to query.
        """
        from jiuwenswarm.server.runtime.team_organization_history import (
            organization_enabled,
        )

        enabled = organization_enabled()
        params = request.params if isinstance(request.params, dict) else {}
        session_id = str(params.get("session_id") or request.session_id or "").strip()
        team_id = str(params.get("team_id") or "").strip()
        requested_organization_id = str(params.get("organization_id") or "").strip()
        channel_id = request.channel_id or "web"
        empty_payload: dict[str, Any] = {
            "organization": None,
            "tasks": [],
            "unclaimed_tasks": [],
            "pending_reviews": [],
            "stats": {},
        }

        backend = self._resolve_team_backend(session_id, team_id) if enabled else None
        db = getattr(backend, "db", None)
        organization_id = str(
            getattr(getattr(backend, "org_task_manager", None), "organization_id", None) or ""
        ).strip()
        if enabled and not organization_id and team_id:
            try:
                persisted = await self._load_persisted_organization(session_id, team_id)
                if persisted is not None:
                    db, organization = persisted
                    organization_id = organization.organization_id
            except Exception:
                logger.exception("[AgentWebSocketServer] historical org.snapshot failed: session_id=%s", session_id)
        if db is None or not organization_id:
            payload: dict[str, Any] = dict(empty_payload)
        elif requested_organization_id and requested_organization_id != organization_id:
            logger.warning(
                "[AgentWebSocketServer] org.snapshot organization mismatch: "
                "session_id=%s team_id=%s requested=%s bound=%s",
                session_id or "-",
                team_id or "-",
                requested_organization_id,
                organization_id,
            )
            payload = dict(empty_payload)
        else:
            payload = await self._build_org_snapshot(
                session_id=session_id,
                team_id=team_id,
                organization_id=organization_id,
                backend=backend,
                db=db,
            )

        logger.info(
            "[AgentWebSocketServer] org.snapshot session_id=%s team_id=%s organization_id=%s tasks=%s",
            session_id or "-",
            team_id or "-",
            organization_id or "-",
            len(payload.get("tasks") or []),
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

    async def _build_org_snapshot(
        self,
        *,
        session_id: str,
        team_id: str,
        organization_id: str,
        backend: Any,
        db: Any = None,
    ) -> dict[str, Any]:
        """Read durable organization state without changing runtime bindings."""
        from openjiuwen.agent_teams.organization.manager import TeamOrganizationManager

        empty_payload: dict[str, Any] = {
            "organization": None,
            "tasks": [],
            "unclaimed_tasks": [],
            "pending_reviews": [],
            "stats": {},
        }

        if db is None:
            db = getattr(backend, "db", None)
        if db is None:
            logger.warning(
                "[AgentWebSocketServer] org.snapshot has no db handle: session_id=%s team_id=%s",
                session_id or "-",
                team_id or "-",
            )
            return empty_payload

        # A historical query may precede Team activation. Never cache its
        # transport-less reader as the manager used for runtime coordination.
        manager = TeamOrganizationManager(
            organization_id=organization_id,
            db=db,
            session_id=session_id or None,
        )
        task_pool = manager.task_pool

        organization = await manager.get_organization()
        if organization is None:
            return empty_payload

        tasks = await task_pool.list_tasks(limit=200)
        unclaimed = [t for t in tasks if t.unclaimed is not None]
        open_tasks = [t for t in tasks if str(t.status) == "OPEN"]

        pending_reviews: list[dict[str, Any]] = []
        if team_id:
            try:
                pending_reviews = await task_pool.list_pending_reviews(team_id=team_id, limit=50)
            except Exception as e:
                logger.warning(
                    "[AgentWebSocketServer] org.snapshot pending reviews failed: "
                    "organization_id=%s team_id=%s error=%s",
                    organization_id,
                    team_id,
                    e,
                )

        status_counts: dict[str, int] = {}
        for task in tasks:
            key = str(task.status)
            status_counts[key] = status_counts.get(key, 0) + 1

        from jiuwenswarm.server.runtime.organization_packages import (
            team_package_availability,
        )

        return {
            "organization": {
                "organization_id": organization.organization_id,
                "display_name": organization.display_name,
                "description": organization.description,
                "owner_team_id": organization.owner_team_id,
                "owner_leader_id": organization.owner_leader_id,
                "leaders": [
                    {
                        "organization_id": leader.organization_id,
                        "team_id": leader.team_id,
                        "leader_id": leader.leader_id,
                        "leader_member_name": leader.leader_member_name,
                        "capabilities": list(leader.capabilities or []),
                        **team_package_availability(leader.team_id),
                    }
                    for leader in organization.leaders
                ],
                "metadata": dict(organization.metadata or {}),
                "unclaimed_task_policy": organization.unclaimed_task_policy.model_dump(),
            },
            "tasks": [task.brief() | {"description": (task.description or "")[:280]} for task in tasks],
            "unclaimed_tasks": [task.brief() for task in unclaimed],
            "pending_reviews": pending_reviews,
            "stats": {
                "total": len(tasks),
                "open": len(open_tasks),
                "unclaimed": len(unclaimed),
                "pending_reviews": len(pending_reviews),
                "by_status": status_counts,
            },
        }

    @staticmethod
    def _resolve_team_backend(session_id: str, team_id: str) -> Any | None:
        """Return only the backend matching this exact session and Team."""
        if not session_id or not team_id:
            return None
        try:
            from openjiuwen.core.runner.runner import GLOBAL_RUNNER

            runtime_mgr = getattr(GLOBAL_RUNNER, "_team_runtime_manager", None)
            pool = getattr(runtime_mgr, "pool", None)
            teams = getattr(pool, "_teams", None)
            if not isinstance(teams, dict):
                return None
            active = teams.get(team_id)
            if active is None or getattr(active, "current_session_id", None) != session_id:
                return None
            return getattr(active.agent, "team_backend", None)
        except Exception as e:
            logger.warning(
                "[AgentWebSocketServer] resolve team backend failed: session_id=%s team_id=%s error=%s",
                session_id,
                team_id,
                e,
            )
        return None

    async def _handle_team_mq_publish(
        self,
        ws: Any,
        request: AgentRequest,
        send_lock: asyncio.Lock,
    ) -> None:
        """Relay one external team event into the active core team runtime."""
        from jiuwenswarm.agents.harness.team import get_team_manager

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
            success, reason = await get_team_manager(channel_id).interact(session_id, payload)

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
        human_agent、回 ok/members。已离队（``shut_down``）的席位不再投递消息，
        与 ``team.snapshot`` 同口径剔除。查不到或异常 → ok=False（payload 不带文案，
        由 gateway 拼"team 不存在"）。
        """
        from jiuwenswarm.agents.harness.team.member_status import is_departed_member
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
            if isinstance(m, dict)
            and m.get("role") == "human_agent"
            and m.get("member_id")
            and not is_departed_member(m.get("status"))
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

        if workflow_handler is None:
            # No live handler (runtime not active / torn down by cancel-stop /
            # process restarted). Fall back to the persisted checkpoint so
            # historical / terminal runs stay queryable — but serve the same
            # cold-start view the runtime would build: a run the old process
            # left ``running`` gets no more events and must read as ``paused``
            # + ``recovered`` (buttons grey, advisory lists it), not as live.
            try:
                from jiuwenswarm.server.runtime.agent_adapter.team_helpers import (
                    _normalize_recovered_runs,
                    restore_workflow_runs,
                )

                restored = _normalize_recovered_runs(
                    restore_workflow_runs(session_id), session_id,
                )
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

        target_id = workflow_id.strip() if isinstance(workflow_id, str) and workflow_id.strip() else None

        def _find_workflow() -> dict[str, Any] | None:
            if not target_id:
                return None
            return next(
                (item for item in workflows if isinstance(item, dict) and item.get("id") == target_id),
                None,
            )

        if action == "list":
            offset = _coerce_int(
                params.get("offset"), default=0, minimum=0, maximum=10_000_000
            )
            limit = _coerce_int(
                params.get("limit"),
                default=_WORKFLOW_LIST_DEFAULT_LIMIT,
                minimum=1,
                maximum=_WORKFLOW_LIST_MAX_LIMIT,
            )
            payload = _build_workflow_list_payload(
                workflows,
                session_id=session_id,
                offset=offset,
                limit=limit,
                total=source_count,
            )
            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=channel_id,
                ok=True,
                payload=payload,
            )
        elif action == "get_workflow":
            if not target_id:
                resp = AgentResponse(
                    request_id=request.request_id,
                    channel_id=channel_id,
                    ok=False,
                    payload={"error": "workflow_id is required for action=get_workflow"},
                )
            else:
                match = _find_workflow()
                if match is None:
                    resp = AgentResponse(
                        request_id=request.request_id,
                        channel_id=channel_id,
                        ok=False,
                        payload={"error": f"workflow not found: {target_id}"},
                    )
                else:
                    phase_offset = _coerce_int(
                        params.get("phase_offset"), default=0, minimum=0, maximum=10_000_000
                    )
                    phase_limit = _coerce_int(
                        params.get("phase_limit"),
                        default=_WORKFLOW_PHASE_DEFAULT_LIMIT,
                        minimum=1,
                        maximum=_WORKFLOW_PHASE_MAX_LIMIT,
                    )
                    payload = _build_workflow_detail_paginated(
                        match,
                        session_id=session_id,
                        phase_offset=phase_offset,
                        phase_limit=phase_limit,
                    )
                    resp = AgentResponse(
                        request_id=request.request_id,
                        channel_id=channel_id,
                        ok=True,
                        payload=payload,
                    )
        elif action == "get_phase":
            phase_id = params.get("phase_id")
            phase_id_str = phase_id.strip() if isinstance(phase_id, str) and phase_id.strip() else None
            if not target_id or not phase_id_str:
                resp = AgentResponse(
                    request_id=request.request_id,
                    channel_id=channel_id,
                    ok=False,
                    payload={
                        "error": "workflow_id and phase_id are required for action=get_phase",
                    },
                )
            else:
                match = _find_workflow()
                if match is None:
                    resp = AgentResponse(
                        request_id=request.request_id,
                        channel_id=channel_id,
                        ok=False,
                        payload={"error": f"workflow not found: {target_id}"},
                    )
                else:
                    agent_offset = _coerce_int(
                        params.get("agent_offset"), default=0, minimum=0, maximum=10_000_000
                    )
                    agent_limit = _coerce_int(
                        params.get("agent_limit"),
                        default=_WORKFLOW_AGENT_DEFAULT_LIMIT,
                        minimum=1,
                        maximum=_WORKFLOW_AGENT_MAX_LIMIT,
                    )
                    payload = _build_phase_detail_paginated(
                        match,
                        session_id=session_id,
                        phase_id=phase_id_str,
                        agent_offset=agent_offset,
                        agent_limit=agent_limit,
                    )
                    resp = AgentResponse(
                        request_id=request.request_id,
                        channel_id=channel_id,
                        ok=payload.get("ok", True),
                        payload=payload,
                    )
        elif action == "get_agent":
            phase_id = params.get("phase_id")
            agent_id = params.get("agent_id")
            phase_id_str = phase_id.strip() if isinstance(phase_id, str) and phase_id.strip() else None
            agent_id_str = agent_id.strip() if isinstance(agent_id, str) and agent_id.strip() else None
            if not target_id or not phase_id_str or not agent_id_str:
                resp = AgentResponse(
                    request_id=request.request_id,
                    channel_id=channel_id,
                    ok=False,
                    payload={
                        "error": "workflow_id, phase_id and agent_id are required for action=get_agent",
                    },
                )
            else:
                match = _find_workflow()
                if match is None:
                    resp = AgentResponse(
                        request_id=request.request_id,
                        channel_id=channel_id,
                        ok=False,
                        payload={"error": f"workflow not found: {target_id}"},
                    )
                else:
                    payload = _build_agent_detail(
                        match,
                        session_id=session_id,
                        phase_id=phase_id_str,
                        agent_id=agent_id_str,
                    )
                    resp = AgentResponse(
                        request_id=request.request_id,
                        channel_id=channel_id,
                        ok=payload.get("ok", True),
                        payload=payload,
                    )
        else:
            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=channel_id,
                ok=False,
                payload={"error": f"unknown action: {action}"},
            )

        payload = resp.payload if isinstance(resp.payload, dict) else {}
        payload_bytes = _json_wire_size(payload)
        has_more = bool(payload.get("has_more")) if isinstance(payload, dict) else False
        error = payload.get("error") if isinstance(payload, dict) and not resp.ok else None
        log_level = logging.WARNING if (not resp.ok or has_more) else logging.INFO
        logger.log(
            log_level,
            "[WF_DBG] command.workflows res ok=%s action=%s source=%s session_id=%s "
            "workflow_id=%s count=%d source_bytes=%d payload_bytes=%d has_more=%s error=%s",
            resp.ok,
            action,
            source,
            session_id,
            wf_id_log,
            source_count,
            source_bytes,
            payload_bytes,
            has_more,
            error,
        )

        wire = encode_agent_response_for_wire(resp, response_id=request.request_id)
        async with send_lock:
            await send_wire_payload(ws, wire)

    async def _handle_swarmflow_pause(self, ws: Any, request: AgentRequest, send_lock: asyncio.Lock) -> None:
        """Handle swarmflow.pause RPC — pause a live swarmflow run by run_id."""
        await self._run_swarmflow_control(ws, request, send_lock, action="pause")

    async def _handle_swarmflow_resume(self, ws: Any, request: AgentRequest, send_lock: asyncio.Lock) -> None:
        """Handle swarmflow.resume RPC — resume a paused swarmflow run by run_id."""
        await self._run_swarmflow_control(ws, request, send_lock, action="resume")

    async def _handle_swarmflow_stop(self, ws: Any, request: AgentRequest, send_lock: asyncio.Lock) -> None:
        """Handle swarmflow.stop RPC — stop a swarmflow run by run_id."""
        await self._run_swarmflow_control(ws, request, send_lock, action="stop")

    async def _run_swarmflow_control(
        self,
        ws: Any,
        request: AgentRequest,
        send_lock: asyncio.Lock,
        *,
        action: str,
    ) -> None:
        """Shared pause/resume/stop control-path handler for a swarmflow run.

        Looks up the session's BackgroundTaskController and applies the requested
        control to the run identified by ``run_id`` (accepting ``run_id`` or the
        ``workflow_run_id`` alias). Returns ok=False with a reason when run_id is
        missing, the team is asleep (no leader harness to host the run — the
        tree-view buttons are greyed then), or no matching run
        is registered on the controller.
        """
        from jiuwenswarm.common.i18n import t
        from jiuwenswarm.enterprise.config.preferred_language import (
            resolve_preferred_language,
        )
        from jiuwenswarm.server.runtime.agent_adapter.team_helpers import (
            classify_swarmflow_control_miss,
            get_background_task_controller,
        )

        session_id = request.session_id or ""
        channel_id = request.channel_id or "web"
        params = request.params if isinstance(request.params, dict) else {}
        run_id = params.get("run_id") or params.get("workflow_run_id")

        from openjiuwen.agent_teams.runtime.pool import RuntimeState
        from openjiuwen.core.runner import Runner

        from jiuwenswarm.agents.harness.team import get_team_manager

        tm = get_team_manager(channel_id)
        active_teams = await Runner.list_active_teams()
        team_runtime_running = any(
            str(info.current_session_id or "") == session_id
            and info.state == RuntimeState.RUNNING
            for info in active_teams
        )
        if not isinstance(run_id, str) or not run_id.strip():
            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=channel_id,
                ok=False,
                payload={"error": "run_id is required"},
            )
        elif not team_runtime_running:
            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=channel_id,
                ok=False,
                payload={
                    "error": t(
                        "enterprise.team.workflow_unavailable",
                        language=resolve_preferred_language(),
                    )
                },
            )
        else:
            run_id = run_id.strip()
            controller = get_background_task_controller(session_id)
            status = {"pause": "paused", "resume": "resumed", "stop": "stopped"}.get(action, "")
            if action == "pause":
                acted = await controller.pause(run_id)
            elif action == "resume":
                acted = await controller.resume(run_id)
            elif action == "stop":
                acted = await controller.stop(run_id)
                # 已解栈的 paused run 没有引擎回发的 WORKFLOW_STOPPED，快照会永远停在
                # paused；由 handler 合成终态 delta（树刷新 + 落盘），不写 journal seal
                # （丢票不 seal，手动 resume_id 仍可续）。active run 由引擎事件路径更新，
                # stop_run 对非 paused run 是 no-op。
                wf_handler = tm.get_workflow_handler(session_id)
                if wf_handler is not None and await wf_handler.stop_run(run_id):
                    acted = True
            else:  # pragma: no cover - internal dispatch only
                acted = False
            if not acted:
                # controller 注册表 miss ≠ run 不存在：run 可能已经自然终态
                # （用户点的是一张停在 running/paused 的陈旧卡片），也可能是
                # 进程重启后注册表清空而状态快照还在。由 team 层找回权威
                # status 一并返回，前端据此纠正卡片并明确提示，而不是
                # 一句 not found。
                miss = classify_swarmflow_control_miss(channel_id, session_id, run_id)
                if miss is not None:
                    resp = AgentResponse(
                        request_id=request.request_id,
                        channel_id=channel_id,
                        ok=False,
                        payload=miss,
                    )
                else:
                    resp = AgentResponse(
                        request_id=request.request_id,
                        channel_id=channel_id,
                        ok=False,
                        payload={"error": "workflow run not found"},
                    )
            else:
                resp = AgentResponse(
                    request_id=request.request_id,
                    channel_id=channel_id,
                    ok=True,
                    payload={"run_id": run_id, "status": status},
                )

        logger.info(
            "[SWARMFLOW] %s req channel_id=%s session_id=%s request_id=%s run_id=%s ok=%s",
            action,
            channel_id,
            session_id,
            request.request_id,
            run_id,
            resp.ok,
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
        subagent_id = params.get("subagent_id")
        try:
            if cursor_protocol:
                if request_cursor is not None and not isinstance(request_cursor, str):
                    raise InvalidHistoryCursor("history cursor must be null or a string")
                # Query-string / gateway may pass "" for a dropped null; treat as first page.
                if isinstance(request_cursor, str) and not request_cursor.strip():
                    request_cursor = None
                data = await asyncio.to_thread(
                    self.get_conversation_history_cursor,
                    session_id,
                    request_cursor,
                    limit=params.get("limit", _HISTORY_PAGE_SIZE),
                    subagent_id=subagent_id if isinstance(subagent_id, str) else None,
                )
            else:
                data = await asyncio.to_thread(
                    self.get_conversation_history,
                    session_id=session_id,
                    page_idx=page_idx,
                    subagent_id=subagent_id if isinstance(subagent_id, str) else None,
                )
        except (InvalidHistoryCursor, HistorySnapshotChanged, HistoryReplayError) as exc:
            error_code = (
                exc.code if isinstance(exc, HistoryReplayError) else (
                    "HISTORY_SNAPSHOT_CHANGED"
                    if isinstance(exc, HistorySnapshotChanged)
                    else "INVALID_HISTORY_CURSOR"
                )
            )
            error_chunk = AgentResponseChunk(
                request_id=request.request_id,
                channel_id=request.channel_id,
                payload={
                    "event_type": "history.message",
                    "status": "error",
                    "error": str(exc),
                    "code": error_code,
                    "session_id": str(session_id or ""),
                    "subagent_id": str(subagent_id or ""),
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
        response_subagent_id = data.get("subagent_id")
        sequence = 0
        # 仅 web 通道走分片流（前端 HistoryRecordReassembler 重组）。
        # 其他通道（tui/acp/...）不认 _part 字段，走旧 _sanitize_history_record_for_wire
        # 单帧 + collapse 路径，维持现状，零回归。
        use_split = request.channel_id == "web"
        if isinstance(messages, list):
            for item in messages:
                if use_split:
                    chunks_for_record = split_history_record_for_stream(item)
                else:
                    chunks_for_record = [_sanitize_history_record_for_wire(item)]
                for chunk_record in chunks_for_record:
                    chunk = AgentResponseChunk(
                        request_id=request.request_id,
                        channel_id=request.channel_id,
                        payload={
                            "event_type": "history.message",
                            "message": chunk_record,
                            "session_id": str(session_id or ""),
                            "subagent_id": str(response_subagent_id or subagent_id or ""),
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
                        sequence=sequence,
                    )
                    sequence += 1
                    sent_chunk = False
                    async with send_lock:
                        sent_chunk = await send_wire_payload(ws, wire)
                    if not sent_chunk:
                        logger.warning(
                            "[AgentWebSocketServer] history 流式响应因 chunk 超限而停止: "
                            "request_id=%s sequence=%s",
                            request.request_id,
                            sequence,
                        )
                        return

        next_seq = sequence

        # Session open / refresh: push full todo snapshot before history "done"
        # so the frontend todo panel restores without reading workspace files.
        # Only the initial page/batch — pagination must not re-flash the panel.
        is_initial_history_batch = (
            cursor_protocol and request_cursor is None
        ) or (not cursor_protocol and page_idx == 1)
        if is_initial_history_batch and isinstance(session_id, str) and session_id.strip():
            todos = await asyncio.to_thread(
                load_todo_snapshot_for_frontend,
                session_id.strip(),
                **_todo_snapshot_session_fields(session_id.strip()),
            )
            if todos is not None:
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
                    sequence=next_seq,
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
                        next_seq,
                        len(todos),
                    )
                next_seq += 1

        session_usage = None
        if not subagent_id and isinstance(session_id, str) and session_id.strip():
            from jiuwenswarm.server.control.history_service import load_history_session_usage

            session_usage = await asyncio.to_thread(
                load_history_session_usage, session_id.strip()
            )

        done_payload: dict[str, Any] = {
            "event_type": "history.message",
            "status": "done",
            "session_id": str(session_id or ""),
            "subagent_id": str(response_subagent_id or subagent_id or ""),
            "total_pages": total_pages,
            "page_idx": page,
            "cursor": request_cursor if cursor_protocol else None,
            "next_cursor": next_cursor,
            "has_more": has_more,
            "snapshot_id": snapshot_id,
            "snapshot_end": snapshot_end,
        }
        usage_revision = session_usage.get("revision") if isinstance(session_usage, dict) else None
        if isinstance(usage_revision, int) and not isinstance(usage_revision, bool) and usage_revision > 0:
            done_payload["session_usage"] = session_usage
        # Parent history cold-start: advertise on-disk subagent buckets so the
        # frontend can fetch per-subagent transcripts even when parent history
        # never persisted chat.subtask_update roster frames (GitCode #4887).
        # Keep the if-condition to <=3 boolean expressions (G.CTL.03).
        parent_session_id = session_id.strip() if isinstance(session_id, str) else ""
        is_parent_history_request = not response_subagent_id and not subagent_id
        if is_initial_history_batch and is_parent_history_request and parent_session_id:
            try:
                discovered_ids = list_session_subagent_ids(parent_session_id)
            except Exception:  # noqa: BLE001
                logger.debug(
                    "[history.get] list_session_subagent_ids failed: session_id=%s",
                    session_id,
                    exc_info=True,
                )
                discovered_ids = []
            if discovered_ids:
                done_payload["subagent_ids"] = discovered_ids
        done_chunk = AgentResponseChunk(
            request_id=request.request_id,
            channel_id=request.channel_id,
            payload=done_payload,
            is_complete=True,
        )
        wire_done = encode_agent_chunk_for_wire(
            done_chunk,
            response_id=request.request_id,
            sequence=next_seq,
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
            if persist.get("ok") is True and self._agent_manager.has_smart_permission_lifecycle(get_config()):
                self._agent_manager.schedule_permissions_reload()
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
        # 提前 import 观测 span 工具（同 interface_deep 处理）：原 import 若放 try 内，
        # 中途异常会让 finally 的 close_agent_run_span 因名字未绑定抛 UnboundLocalError。
        from openjiuwen.harness.observability import (  # noqa: E402
            close_agent_run_span,
            open_agent_run_span,
        )

        from jiuwenswarm.agents.harness.agent_observability import (  # noqa: E402
            sync_agent_observability,
        )
        _run_span: Any = None
        summary = ""
        try:
            session_id = request.session_id or "default"
            params = request.params or {}

            channel_id = request.channel_id or "default"
            mode, sub_mode, canonical_mode = resolve_agent_request_mode(params.get("mode", "agent"))
            agent_mode = "agent" if mode == "auto_harness" else mode
            # 同 command.btw：先按 session_id 找承载会话的 agent，按 mode 兜底会命中影子 agent。
            agent = self._agent_manager.get_agent_for_session_nowait(
                channel_id=channel_id,
                session_id=session_id,
            )
            if agent is None:
                agent = await self._agent_manager.get_agent(
                    channel_id=channel_id,
                    mode=agent_mode,
                    project_dir=resolve_request_project_dir(request),
                    sub_mode=sub_mode,
                )

            if agent is None:
                raise ValueError("Failed to get agent")

            # /compact 同 /btw：非 chat 通道 RPC 需先 ensure_instance 懒构建根 DeepAgent，
            # 否则 self._instance 为 None 时 compress_context 会直接 noop（误报"无需压缩"）。
            await agent.ensure_instance()

            # 手动压缩发生在 agent turn 之外，本无录制中的 root span，compaction.completed
            # 轨迹事件会因 ContextCompressionObservabilityBridge 找不到 parent 而被丢弃。
            # 与 chat 流式路径一致，先同步 observability 再开一个 run root span（session-keyed
            # registry），使压缩状态回调能解析到 parent，事件进入轨迹 v2 展示。
            # A config change makes this restart the trajectory runtime, which
            # joins writer threads; keep that off the event loop.
            await asyncio.to_thread(sync_agent_observability)
            execution_subject = None
            if is_team_mode(canonical_mode):
                from jiuwenswarm.agents.harness.team import get_team_manager

                team_agent = get_team_manager(channel_id).get_team_agent(session_id)
                if team_agent is not None:
                    execution_subject = team_agent.observability_execution_subject(session_id)
            # No turn id: manual /compact runs outside any ReAct loop, so it
            # belongs to no turn. Claiming one (the request id used to stand in
            # for it) split the session's turn numbering with a span that is
            # not a turn at all. The viewer places a run that names no turn
            # between the turns it happened between.
            #
            # The run span's mode must be the canonical three-segment value
            # (``agent.work.normal`` ...), the same the chat path stamps. The
            # trajectory store only serves traces whose ``agent_mode`` is
            # canonical, so a legacy ``agent`` / ``agent.plan`` here hid the
            # whole compaction trace from the viewer: its compaction.completed
            # event vanished, and the next context commit was reported as a
            # sequence gap.
            _trajectory_mode = deprecate_mode(canonical_mode)
            _run_span = open_agent_run_span(
                session_id=session_id,
                mode=_trajectory_mode,
                request_id=request.request_id,
                run_id=request.request_id,
                execution_subject=execution_subject,
            )
            try:
                # TODO(compact): Keep command.compact on its original path; extension integration is deferred.
                # options = {"session_id": session_id, "return_state": True,
                #            "processor_types": _MANUAL_COMPACT_PROCESSOR_TYPES}
                # instructions = params.get("instructions")
                # if instructions is not None:
                #     if not isinstance(instructions, str):
                #         raise ValueError("compact instructions must be a string")
                #     options["instructions"] = instructions
                # result_data = await agent.compress_context(**options)

                result_data = await agent.compress_context(
                    session_id=session_id,
                    return_state=True,
                    processor_types=_MANUAL_COMPACT_PROCESSOR_TYPES,
                )

                result = result_data.get("result")
                stats = result_data.get("stats")
                state = result_data.get("state") if isinstance(result_data.get("state"), dict) else {}
                summary = str(
                    result_data.get("compact_summary")
                    or state.get("compact_summary")
                    or result_data.get("summary")
                    or ""
                ).strip()

                if result == "compressed" and summary:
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
                    await self.send_push({
                        "channel_id": channel_id,
                        "session_id": session_id,
                        "payload": build_manual_compact_state(state, summary, stats),
                    })

                # /compact runs outside the normal model-call stream, so the
                # Core usage rail has no provider response from which to emit
                # an authoritative input-token total. Ask the adapter for a
                # canonical post_compact local-measurement snapshot and route
                # it through both history and the live push path so the UI
                # reflects the newly compacted context now.
                if result in {"compressed", "noop"}:
                    build_usage_event = getattr(agent, "get_context_usage_event", None)
                    if callable(build_usage_event):
                        try:
                            usage_payload = await build_usage_event(
                                session_id=session_id,
                                request_id=request.request_id,
                            )
                        except Exception:  # usage telemetry must not fail /compact
                            logger.warning(
                                "[AgentWebSocketServer] manual context usage event failed",
                                exc_info=True,
                            )
                        else:
                            if isinstance(usage_payload, dict):
                                append_history_record(
                                    session_id=session_id,
                                    request_id=request.request_id,
                                    channel_id=channel_id,
                                    role="assistant",
                                    event_type="context.usage",
                                    content="",
                                    timestamp=_dt.datetime.now().timestamp(),
                                    extra={
                                        key: value
                                        for key, value in usage_payload.items()
                                        if key != "event_type"
                                    },
                                    mode=params.get("mode", "unknown"),
                                )
                                await self.send_push({
                                    "channel_id": channel_id,
                                    "session_id": session_id,
                                    "payload": usage_payload,
                                })

                resp = AgentResponse(
                    request_id=request.request_id,
                    channel_id=request.channel_id,
                    ok=True,
                    payload={
                        "result": result,
                        "stats": stats,
                        # TODO(compact): Do not add extension decisions to the native command response yet.
                        # **({"skip": result_data["skip"]} if result_data.get("skip") else {}),
                        **({"summary": summary} if summary else {}),
                        **({"compact_summary": summary} if summary else {}),
                    },
                )
            finally:
                close_agent_run_span(
                    _run_span,
                    session_id=session_id,
                    output=summary,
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

            # command.compact_partial 同 /compact、/btw：非 chat 通道 RPC 需先
            # ensure_instance 懒构建根 DeepAgent，否则 self._instance 为 None 时
            # 压缩逻辑直接 noop（误报"无需压缩"）。
            await agent.ensure_instance()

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
            mode, sub_mode, canonical_mode = resolve_agent_request_mode(
                params.get("mode", "agent")
            )
            agent_mode = "agent" if mode == "auto_harness" else mode

            agent = await self._agent_manager.get_agent(
                channel_id=channel_id,
                mode=agent_mode,
                project_dir=resolve_request_project_dir(request),
                sub_mode=sub_mode,
            )

            if agent is None:
                raise ValueError("Failed to get agent")

            result_data = await agent.generate_recap(
                session_id=session_id,
                current_mode=canonical_mode,
            )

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

            agent = self._agent_manager.get_agent_for_session_nowait(
                channel_id=channel_id,
                session_id=session_id,
            )
            if agent is None:
                agent = await self._agent_manager.get_agent(
                    channel_id=channel_id,
                    mode=agent_mode,
                    project_dir=resolve_request_project_dir(request),
                    sub_mode=sub_mode,
                )

            if agent is None:
                raise ValueError("Failed to get agent")

            # /btw 是非 chat 通道 RPC：根适配器默认只作路由/模板，模型在 create_instance
            # 时被 _skip_own_instance_build 跳过、self._model 为 None。先 ensure_instance 懒构建
            # 根 DeepAgent（含模型），否则 _call_model_for_recap 报 "[oneshot] no model instance available"。
            await agent.ensure_instance()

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
        from jiuwenswarm.server.runtime.session.git_diff_status import (
            get_session_extra_history_roots,
        )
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
                        from jiuwenswarm.agents.harness.common.memory.config import (
                            clear_config_cache,
                        )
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
                key_sensitive = any(t in key_text for t in _MCP_KEY_SENSITIVE_SUBSTRINGS)
                value_sensitive = any(t in value_text for t in ("bearer ", "api-key ", "secret-"))
                if (key_sensitive or value_sensitive) and not isinstance(value, (dict, list)):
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
            from jiuwenswarm.common.windows_cli_paths import resolve_preserved_cli_path

            command = resolve_preserved_cli_path(server_payload.get("command", ""))
            if not command:
                return True, "skipped: no command"
            from jiuwenswarm.common.mcp_config import resolve_node_package_runner
            command, _ = resolve_node_package_runner(command, [])
            # stdio 预检查改为纯静态校验,静态校验零 spawn、零 anyio。
            if not shutil.which(command):
                return False, f"{name} (stdio) pre-check failed: command not found in PATH: {command}"
            raw_args = server_payload.get("args") or []
            if isinstance(raw_args, list):
                for arg in raw_args:
                    if not isinstance(arg, str):
                        continue
                    arg = resolve_preserved_cli_path(arg)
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
            from jiuwenswarm.common.mcp_config import build_remote_mcp_transport

            payload["server_path"] = url
            payload["client_type"], params = build_remote_mcp_transport(transport, server_payload)
            if isinstance(server_payload.get("headers"), dict):
                params["headers"] = {str(k): str(v) for k, v in server_payload["headers"].items()}
            if params:
                payload["params"] = params

        cfg = McpServerConfig(**payload)
        # ToolMgr ships in openjiuwen and offers no public constructor for a client.
        client = ToolMgr._create_client(cfg)  # pylint: disable=protected-access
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
            except Exception as exc:  # noqa: BLE001
                # disconnect runs anyio task-group teardown which raises an
                # ExceptionGroup (Exception subclass) on SSE/HTTP streamable
                # clients. The pre-check already returns a (ok, msg) tuple, so
                # just swallow the disconnect error.
                logger.debug(
                    "[mcp] pre-check disconnect for %s failed: %r", name, exc,
                )

    @staticmethod
    async def _pre_check_mcp_http_auth(
        server_payload: dict[str, Any]
    ) -> tuple[bool, str]:
        """Config-time HTTP probe: reject bad auth (401/403), timeouts, and
        unreachable hosts before writing config.yaml. Delegates to
        ``preflight_mcp_server_reachable`` (shared with cold-start) so both
        gates stay identical. See that function for the anyio-corruption
        rationale.
        """
        from jiuwenswarm.common.mcp_config import (
            build_mcp_server_config,
            preflight_mcp_server_reachable,
        )

        name = str(server_payload.get("name", "") or "").strip()
        transport = str(server_payload.get("transport", "") or "").strip().lower()
        cfg = build_mcp_server_config(server_payload, server_id_scope="jiuwenswarm")
        if cfg is None:
            return False, f"{name} ({transport}) pre-check failed: invalid config entry"
        ok, reason = await preflight_mcp_server_reachable(cfg)
        if ok:
            return True, f"{name} ({transport}) pre-check passed: {reason}"
        return False, f"{name} ({transport}) pre-check failed: {reason}"

    @staticmethod
    async def _fetch_mcp_tools_from_config(entry: dict[str, Any]) -> list[dict[str, Any]]:
        """Create a temporary MCP connection from config entry and list tools.

        Thin delegate to the shared :func:`fetch_mcp_tools_via_temp_connection`
        so the gateway-layer ``mcp.show`` and the agent-layer command.mcp paths
        use one implementation (placeholder resolve, anyio exception-group
        coercion, disconnect cleanup all live in one place)."""
        from jiuwenswarm.common.mcp_config import fetch_mcp_tools_via_temp_connection
        return await fetch_mcp_tools_via_temp_connection(entry)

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
            else:
                # openjiuwen's StdioServerParameters requires args as a list;
                # None fails validation. Default [] for a bare command.
                payload["args"] = []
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
            if "server_tls_verify" in merged:
                payload["server_tls_verify"] = merged["server_tls_verify"] is not False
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

    async def _persist_and_probe_mcp(
        self,
        request: AgentRequest,
        payload: dict[str, Any],
        old_item: dict[str, Any] | None,
        types: McpUpsertTypes,
        item: dict[str, Any] | None = None,
    ) -> AgentResponse:
        """Shared add/update persistence + live-connect probe.

        Unchanged re-upsert stays ``connected`` (no probe, no reload). A
        changed/new MCP is written ``connecting``, then probed before reload:
        on failure roll back and return ``types.fail`` without reloading;
        on success flip to ``connected`` and reload. config.yaml legacy stock
        skips the probe (no connection_state, state.json-only rollback).
        """
        name = str(payload.get("name", "") or "").strip()
        # old_item may carry internal fields (e.g. server_id_scope) the
        # normalized payload never emits — diff only the payload's fields,
        # else a state.json MCP always looks changed and gets needlessly probed.
        if old_item is None:
            config_changed = True
        else:
            old_relevant = {k: old_item[k] for k in payload if k in old_item}
            config_changed = old_relevant != payload
        if not config_changed:
            logger.info("[command.mcp] add/update skipped reload: '%s' config unchanged", name)
        # config.yaml legacy stock has no connection_state and no state.json
        # rollback target — skip the probe; keep the direct write+reload path.
        is_config_yaml = any(
            str(s.get("name", "")).strip() == name
            for s in get_config_yaml_mcp_servers()
        )
        upsert_mcp_server(
            payload,
            state="connected" if is_config_yaml
            else ("connecting" if config_changed else "connected"),
        )
        if not config_changed:
            resp_payload: dict[str, Any] = {
                "type": "updated", "name": payload["name"], "applied": True,
            }
            if item is not None:
                resp_payload["item"] = item
            return AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=True,
                payload=resp_payload,
            )
        if is_config_yaml:
            probe_ok, probe_reason = True, ""
        else:
            probe_ok, probe_reason = (
                await self._agent_manager.probe_mcp_live_connection(name)
                if name else (True, "")
            )
        if not probe_ok:
            logger.warning("[command.mcp] live-probe failed: %s", probe_reason)
            from jiuwenswarm.common.mcp_config import (
                PROBE_AUTH_REJECTED,
                classify_probe_failure,
            )
            failure = classify_probe_failure(probe_reason)
            try:
                from jiuwenswarm.server.runtime.mcp.registry import (
                    rollback_failed_connect,
                )
                rollback_failed_connect(
                    name, wipe_credentials=failure["code"] == PROBE_AUTH_REJECTED,
                )
            except Exception as rollback_exc:  # noqa: BLE001
                logger.warning("[command.mcp] rollback '%s' failed: %s", name, rollback_exc)
            return AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=False,
                payload={**failure, "type": types.fail, "name": payload["name"]},
            )
        if not is_config_yaml:
            try:
                from jiuwenswarm.server.runtime.mcp.state_store import set_mcp_state
                set_mcp_state(name, state="connected")
            except Exception as state_exc:  # noqa: BLE001
                logger.warning("[command.mcp] flip '%s' to connected failed: %s", name, state_exc)
        applied = True
        error_message = ""
        try:
            await self._agent_manager.reload_agents_config(get_config(), None)
        except Exception as reload_exc:  # noqa: BLE001
            applied = False
            error_message = str(reload_exc)
            logger.warning("[command.mcp] reload after %s failed: %s", types.fail, reload_exc)
        resp_payload = {
            "type": types.ok,
            "name": payload["name"],
            "applied": applied,
        }
        if error_message:
            resp_payload["error"] = error_message
        if item is not None:
            resp_payload["item"] = item
        return AgentResponse(
            request_id=request.request_id,
            channel_id=request.channel_id,
            ok=True,
            payload=resp_payload,
        )

    @staticmethod
    def _command_mcp_internal_state(request: AgentRequest) -> AgentResponse:
        """Gateway 内部状态访问：command.mcp 的受限 action 族。

        为 gateway 侧远端 provider（拆仓后 ``server_store_bridge`` 的替代）
        暴露 MCP 连接状态/注册表/凭据三个域的原子读写。与 UI 导向的
        list/show/add/enable/update 不同，这些响应**不脱敏**（config 视图
        构建与凭据解析需要原始数据），因此整族 action 仅对 gateway 的
        内部通道放行，其余通道一律拒绝。
        """
        if str(getattr(request, "channel_id", "") or "") != "gateway":
            return AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=False,
                payload={
                    "error": "internal MCP state actions are gateway-only",
                    "code": "PERMISSION",
                },
            )
        params = request.params if isinstance(request.params, dict) else {}
        action = str(params.get("action", "") or "").strip().lower()
        name = str(params.get("name", "") or "").strip()

        def _ok(payload: dict[str, Any]) -> AgentResponse:
            return AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=True,
                payload=payload,
            )

        try:
            if action == "state_config_view":
                # config.py 视图循环的服务端整段执行：一次往返替代逐记录
                # is_stale/record_to_entry 的 N 次调用。
                from jiuwenswarm.server.runtime.mcp import registry as mcp_registry
                from jiuwenswarm.server.runtime.mcp import state_store

                entries = []
                for rec in state_store.list_connected_mcps():
                    rec_name = str(rec.get("name", "") or "")
                    if not rec_name or mcp_registry.is_stale_marketplace_record(rec_name, rec):
                        continue
                    entry = state_store.record_to_mcp_entry(rec_name, rec)
                    if entry is not None:
                        entries.append(entry)
                return _ok({"type": "state_config_view", "entries": entries})

            from jiuwenswarm.server.runtime.mcp import state_store

            if action == "state_list":
                view = str(params.get("view", "connected") or "connected").strip()
                view_map = {
                    "connected": state_store.list_connected_mcps,
                    "truly_connected": state_store.list_truly_connected_mcps,
                    "connecting": state_store.list_connecting_mcps,
                    "tui_enabled": state_store.list_tui_enabled_mcps,
                    "registered": state_store.list_registered_mcps,
                }
                items = view_map.get(view, state_store.list_connected_mcps)()
                return _ok({"type": "state_list", "view": view, "items": items})
            if action == "state_get_record":
                return _ok({"record": state_store.get_mcp_record(name)})
            if action == "state_upsert":
                record = state_store.upsert_mcp_record(
                    name,
                    params.get("entry") or {},
                    state=str(params.get("state", "connected") or "connected"),
                    integration_type=params.get("integration_type"),
                    skills=params.get("skills"),
                    enabled=params.get("enabled"),
                )
                return _ok({"record": record})
            if action == "state_set_enabled":
                state_store.set_mcp_enabled(name, enabled=bool(params.get("enabled")))
                return _ok({})
            if action == "state_remove":
                return _ok({"record": state_store.remove_mcp_record(name)})
            if action == "oauth_callback":
                # 已移交异步方法 _command_mcp_oauth_callback（外部 HTTP 往返）
                raise AssertionError("unreachable: oauth_callback dispatches to the async handler")
            if action == "credential_get_all":
                from jiuwenswarm.server.runtime.mcp.credential import CredentialStore

                return _ok({"tokens": CredentialStore().get_all(name)})
            if action == "credential_resolve":
                from jiuwenswarm.server.runtime.mcp.credential import (
                    CredentialStore,
                    resolve_placeholders,
                )

                resolved = resolve_placeholders(
                    params.get("entry") or {}, CredentialStore(), name or None
                )
                return _ok({"entry": resolved})
        except Exception as exc:  # noqa: BLE001
            logger.exception("[AgentWebSocketServer] command.mcp internal state failed: %s", exc)
            return AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=False,
                payload={"error": str(exc), "code": "MCP_INTERNAL"},
            )
        return AgentResponse(
            request_id=request.request_id,
            channel_id=request.channel_id,
            ok=False,
            payload={"error": f"unknown internal action: {action}", "code": "MCP_BAD_REQUEST"},
        )

    async def _command_mcp_oauth_callback(self, ws: Any, request: AgentRequest) -> AgentResponse:
        """``oauth_callback`` 的异步形态：换码经 to_thread 执行（见分发处注释）。

        门控为**连接级身份**（P1 修正）：``X-Jiuwen-Gateway-Internal`` 握手
        头部须携带与 ``JIUWENSWARM_GATEWAY_INTERNAL_TOKEN`` 一致的共享密
        钥——头部在 WS 握手时绑定到连接，浏览器/任意客户端无法经请求
        载荷伪造（channel_id 是载荷字段，不能作权限判据）。密钥未配置
        时 fail-closed（内部 action 一律拒绝并给出运维指引）。
        """
        expected = os.getenv("JIUWENSWARM_GATEWAY_INTERNAL_TOKEN", "").strip()
        headers = getattr(ws, "request_headers", None) or {}
        provided = ""
        try:
            provided = str(headers.get("X-Jiuwen-Gateway-Internal", "") or "").strip()
        except Exception:
            provided = ""
        if not expected or not provided or provided != expected:
            logger.warning(
                "[AgentWebSocketServer] oauth_callback rejected: gateway internal token mismatch"
            )
            return AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=False,
                payload={
                    "error": "gateway internal actions require a connection-level token "
                    "(set JIUWENSWARM_GATEWAY_INTERNAL_TOKEN on both Gateway and AgentServer)",
                    "code": "PERMISSION",
                },
            )
        params = request.params if isinstance(request.params, dict) else {}
        try:
            from jiuwenswarm.server.runtime.mcp import registry as mcp_registry

            completed = await mcp_registry.complete_oauth_callback_async(
                params.get("query") or {}
            )
            return AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=True,
                payload={"completed": bool(completed)},
            )
        except Exception as exc:  # noqa: BLE001
            logger.exception("[AgentWebSocketServer] command.mcp oauth callback failed: %s", exc)
            return AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=False,
                payload={"error": str(exc), "code": "MCP_INTERNAL"},
            )

    async def _handle_command_mcp(self, ws: Any, request: AgentRequest, send_lock: asyncio.Lock) -> None:
        try:
            params = request.params or {}
            action = str(params.get("action", "list")).strip().lower()

            if action == "oauth_callback":
                # 换码含外部 HTTP 往返（IdP 最长 20s），必须经异步孪生走
                # to_thread，不得在事件循环上同步执行（否则冻结本进程
                # 全部通道的流式帧与心跳）
                resp = await self._command_mcp_oauth_callback(ws, request)
            elif action == "list":
                items = [self._mask_sensitive_fields(item) for item in get_mcp_servers()]
                resp = AgentResponse(
                    request_id=request.request_id,
                    channel_id=request.channel_id,
                    ok=True,
                    payload={
                        "type": "list",
                        "items": items,
                        **({"cache": items.cache} if hasattr(items, "cache") else {}),
                    },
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

                # Reject a broken MCP entry before it is persisted to config.yaml;
                # a bad entry (e.g. wrong Bearer → HTTP 401) surviving to
                # cold-start corrupts the anyio task group ("restart then can't
                # chat" symptom).
                pre_check_failed = False
                if bool(server_payload.get("enabled", True)):
                    _need_pre_check = False
                    _transport = str(server_payload.get("transport", "") or "").strip().lower()
                    if _transport == "stdio":
                        # Static-only probe (zero spawn): verify command in PATH
                        # and arg paths exist, catching typos like "pyhton".
                        _need_pre_check = bool(server_payload.get("command", ""))
                    elif _transport in ("sse", "http", "streamable-http", "streamable_http"):
                        # HTTP-family always probed via pure httpx (never
                        # client.connect(), which leaks on 401/timeout).
                        _need_pre_check = True
                    if _need_pre_check:
                        if _transport == "stdio":
                            check_ok, check_msg = await self._pre_check_mcp_server(server_payload)
                        else:
                            check_ok, check_msg = await self._pre_check_mcp_http_auth(server_payload)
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
                    name = server_payload.get("name", "")
                    old_item = get_mcp_server_config(name) if name else None
                    resp = await self._persist_and_probe_mcp(
                        request, server_payload, old_item,
                        types=McpUpsertTypes(ok="added", fail="add_failed"),
                    )
            elif action in {"enable", "disable"}:
                name = str(params.get("name", "")).strip()
                if not name:
                    raise ValueError("MCP server name is required")
                enabled = action == "enable"

                # 读取旧状态以判断 enabled 是否真的变化（容忍读取失败/不存在，
                # 此时回退为"按变化处理"，由 set_mcp_server_enabled 自己
                # 校验存在性并在缺失时抛 KeyError 交外层统一处理）。
                old_enabled = None
                try:
                    old_item = get_mcp_server_config(name)
                    if old_item is not None:
                        old_enabled = bool(old_item.get("enabled", True))
                except Exception:  # noqa: BLE001
                    old_enabled = None

                # set_mcp_server_enabled 双查(state.json 优先，兜底 config.yaml)，
                # 在 server 不存在时抛 KeyError，由外层统一返回 MCP_NOT_FOUND。
                item = set_mcp_server_enabled(name, enabled)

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
                # remove_mcp_server 双查(state.json 优先，兜底 config.yaml)，
                # 在 server 不存在时抛 KeyError，由外层统一返回 MCP_NOT_FOUND，
                # 且不会触发 reload（删除不存在 = 无变化）。
                removed = remove_mcp_server(name)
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

                # Same config-time pre-check as add: reject before upserting
                # (avoid cold-start 401 → anyio corruption). Kept from develop's
                # HTTP/stdio pre-check enhancement; the upsert target switched
                # to upsert_mcp_server (state.json-routing) to match the
                # dynamic-loading MCP feature on the feature branch.
                pre_check_failed = False
                if bool(normalized.get("enabled", True)):
                    _transport = str(normalized.get("transport", "") or "").strip().lower()
                    if _transport in ("sse", "http", "streamable-http", "streamable_http"):
                        check_ok, check_msg = await self._pre_check_mcp_http_auth(normalized)
                    elif _transport == "stdio":
                        check_ok, check_msg = await self._pre_check_mcp_server(normalized)
                    else:
                        check_ok, check_msg = True, "skipped"
                    if not check_ok:
                        logger.warning("[command.mcp] update pre-check failed: %s", check_msg)
                        resp = AgentResponse(
                            request_id=request.request_id,
                            channel_id=request.channel_id,
                            ok=False,
                            payload={
                                "type": "update_failed",
                                "name": normalized["name"],
                                "error": check_msg,
                            },
                        )
                        pre_check_failed = True

                if not pre_check_failed:
                    upd_name = normalized.get("name", "")
                    old_item = get_mcp_server_config(upd_name) if upd_name else None
                    resp = await self._persist_and_probe_mcp(
                        request, normalized, old_item,
                        types=McpUpsertTypes(ok="updated", fail="update_failed"),
                        item=self._mask_sensitive_fields(normalized),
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

    async def _get_asset_publish_api(self):
        async with self._asset_publish_lock:
            if self._asset_publish_api is None:
                from jiuwenswarm.common.utils import get_workspace_dir
                from jiuwenswarm.server.runtime.marketplace.asset_publish_api import (
                    AssetPublishAPI,
                )
                api = AssetPublishAPI(get_workspace_dir() / "marketplace" / "publishing")
                try:
                    await api.start()
                except BaseException:
                    await api.close()
                    raise
                self._asset_publish_api = api
            return self._asset_publish_api

    async def _start_asset_services(self):
        available = True
        try:
            await self._get_asset_publish_api()
        except Exception:
            logger.warning("[AssetPublish] startup unavailable; requests may retry initialization")
            available = False
        try:
            from jiuwenswarm.common.utils import get_agent_workspace_dir
            from jiuwenswarm.server.runtime.marketplace.hub_catalog_cache import (
                start_hub_catalog_preload,
            )
            from jiuwenswarm.server.runtime.skill.skill_manager import SkillManager
            await start_hub_catalog_preload(SkillManager(workspace_dir=str(get_agent_workspace_dir())))
        except Exception:
            logger.warning("[HubCatalog] preload unavailable; requests may load on demand")
            available = False
        return available

    async def _handle_asset_publish(self, ws, request, send_lock):
        from jiuwenswarm.server.runtime.marketplace.asset_publish_api import (
            PublishAPIError,
        )
        try:
            if request.channel_id != "web":
                raise PublishAPIError("WEB_CHANNEL_REQUIRED")
            preparation = getattr(self, "_preparation_registry", None)
            if preparation is not None:
                self._asset_start_task = preparation.start("assets")
            api = await self._get_asset_publish_api()
            payload = await api.call(request.req_method.value.rsplit(".", 1)[-1], request.params or {},
                                     gateway_user=request.user_id)
            ok = True
        except PublishAPIError as exc:
            payload = {"code": exc.code, "error": exc.code, "can_submit": False,
                       "errors": [{"code": exc.code, "field": exc.field}]}
            ok = False
        except Exception:
            # Do not log request params, authentication or arbitrary exception bodies.
            payload = {"code": "PUBLISH_UNAVAILABLE", "error": "PUBLISH_UNAVAILABLE", "can_submit": False}
            ok = False
        response = AgentResponse(request_id=request.request_id, channel_id=request.channel_id,
                                 ok=ok, payload=payload, agent_ref=request.agent_ref)
        wire = encode_agent_response_for_wire(response, response_id=request.request_id)
        async with send_lock:
            await send_wire_payload(ws, wire)

    async def _handle_mcp_rescan(
        self, ws: Any, request: AgentRequest, send_lock: asyncio.Lock
    ) -> None:
        """Handle ``mcp.rescan`` RPC: force a scan for an installed MCP package."""
        try:
            from jiuwenswarm.server.runtime.mcp.rescan import execute_rescan

            ok, payload = await execute_rescan(request.params or {})
            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=ok,
                payload=payload,
            )
        except Exception as exc:  # noqa: BLE001
            logger.exception("[AgentWebSocketServer] mcp.rescan failed: %s", exc)
            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=False,
                payload={
                    "success": False,
                    "type": "internal_error",
                    "error": str(exc),
                    "code": "MCP_INTERNAL",
                    "error_code": "MCP_INTERNAL",
                },
            )
        wire = encode_agent_response_for_wire(resp, response_id=request.request_id)
        async with send_lock:
            await send_wire_payload(ws, wire)

    async def _handle_mcp_list(
        self, ws: Any, request: AgentRequest, send_lock: asyncio.Lock
    ) -> None:
        """Handle ``mcp.list`` RPC: list marketplace MCPs (read-only).

        filter: builtin(单机广场) | hub(企业远端广场) | local(我的)。
        单机省略时由 marketplace 默认 builtin；企业必须显式 hub|local。
        web 不转发此入口（网关本地已处理），保留只为语义对齐。
        """
        try:
            from jiuwenswarm.server.runtime.mcp.marketplace import (
                list_mcps_with_hub,
            )
            params = request.params or {}
            filter_val = str(params.get("filter") or "").strip().lower() or None
            items = await list_mcps_with_hub(
                filter_val,
                cache_mode=params.get("cache_mode"),
                refresh=params.get("refresh") is True,
                query=str(params.get("query") or ""),
                source_id=str(params.get("source_id") or "").strip() or None,
                metadata=request.metadata if isinstance(request.metadata, dict) else None,
            )
            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=True,
                payload={"type": "list", "items": items, **({"cache": items.cache} if hasattr(items, "cache") else {})},
            )
        except Exception as exc:  # noqa: BLE001
            logger.exception("[AgentWebSocketServer] mcp.list failed: %s", exc)
            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=False,
                payload={"type": "internal_error", "error": str(exc), "code": "MCP_INTERNAL"},
            )
        wire = encode_agent_response_for_wire(resp, response_id=request.request_id)
        async with send_lock:
            await send_wire_payload(ws, wire)

    async def _handle_mcp_show(
        self, ws: Any, request: AgentRequest, send_lock: asyncio.Lock
    ) -> None:
        """Handle ``mcp.show`` RPC: return one MCP detail with tools."""
        try:
            from jiuwenswarm.server.runtime.mcp.marketplace import show_mcp_with_hub
            params = request.params or {}
            name = str(params.get("id") or params.get("name") or "").strip()
            if not name:
                raise ValueError("mcp id or name is required")
            item = await show_mcp_with_hub(
                name,
                source_id=str(params.get("source_id") or "").strip() or None,
                metadata=request.metadata if isinstance(request.metadata, dict) else None,
            )
            if item is None:
                raise KeyError(f"mcp '{name}' not found")
            # Connected MCP but ToolMgr returned no tools: fall back to a
            # temporary connection. Shared with the gateway-layer show so the
            # fallback logic lives in one place (fill_mcp_tools_fallback).
            from jiuwenswarm.common.mcp_config import fill_mcp_tools_fallback
            await fill_mcp_tools_fallback(item, name)
            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=True,
                payload={"type": "detail", "item": item},
            )
        except KeyError as exc:
            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=False,
                payload={"type": "show_failed", "error": str(exc), "code": "MCP_NOT_FOUND"},
            )
        except ValueError as exc:
            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=False,
                payload={"type": "bad_request", "error": str(exc), "code": "MCP_BAD_REQUEST"},
            )
        except Exception as exc:  # noqa: BLE001
            logger.exception("[AgentWebSocketServer] mcp.show failed: %s", exc)
            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=False,
                payload={"type": "internal_error", "error": str(exc), "code": "MCP_INTERNAL"},
            )
        wire = encode_agent_response_for_wire(resp, response_id=request.request_id)
        async with send_lock:
            await send_wire_payload(ws, wire)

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

    async def _handle_mcp_install(
        self, ws: Any, request: AgentRequest, send_lock: asyncio.Lock
    ) -> None:
        """Download, install, and connect a Hub MCP in one interaction."""
        try:
            from jiuwenswarm.server.runtime.mcp.marketplace import install_hub_mcp
            from jiuwenswarm.server.runtime.mcp.registry import CliConnectError

            params = request.params or {}
            asset_id = str(params.get("id") or "").strip()
            item = await install_hub_mcp(
                asset_id,
                source_id=str(params.get("source_id") or "").strip() or None,
                version_id=str(params.get("version_id") or "").strip() or None,
                package_name=str(params.get("package_name") or "").strip() or None,
                metadata=request.metadata if isinstance(request.metadata, dict) else None,
            )
            name = str(item.get("name") or "").strip()
            # Connect failure is non-fatal after a successful download.
            try:
                connect = await self._run_mcp_connect_flow(
                    name, rollback_on_probe_failure=False
                )
            except CliConnectError as cli_exc:
                connect = {
                    "type": "connect_failed",
                    "error": str(cli_exc),
                    "code": cli_exc.code,
                    "runtime": cli_exc.runtime,
                    "install_cmd": cli_exc.install_cmd,
                    "name": name,
                }
            except Exception as connect_exc:  # noqa: BLE001
                logger.warning(
                    "[AgentWebSocketServer] mcp.install connect step failed for '%s': %s",
                    name, connect_exc,
                )
                connect = {
                    "type": "connect_failed",
                    "error": str(connect_exc),
                    "code": "MCP_INTERNAL",
                    "name": name,
                }
            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=True,
                payload={"type": "installed", "item": item, "connect": connect},
            )
        except (KeyError, ValueError) as exc:
            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=False,
                payload={"type": "install_failed", "error": str(exc), "code": "MCP_BAD_REQUEST"},
            )
        except Exception as exc:  # noqa: BLE001
            logger.exception("[AgentWebSocketServer] mcp.install failed: %s", exc)
            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=False,
                payload={"type": "install_failed", "error": str(exc), "code": "MCP_INTERNAL"},
            )
        wire = encode_agent_response_for_wire(resp, response_id=request.request_id)
        async with send_lock:
            await send_wire_payload(ws, wire)

    async def _handle_mcp_uninstall(
        self, ws: Any, request: AgentRequest, send_lock: asyncio.Lock
    ) -> None:
        """Disconnect and remove an installed Hub MCP package."""
        try:
            from jiuwenswarm.server.runtime.mcp.marketplace import uninstall_hub_mcp

            asset_id = str((request.params or {}).get("id") or "").strip()
            item = await asyncio.to_thread(uninstall_hub_mcp, asset_id)
            name = str(item.get("name") or "").strip()
            applied = True
            error_message = ""
            agent_manager = getattr(self, "_agent_manager", None)
            if item.get("removed", True) and agent_manager is not None and name:
                try:
                    await asyncio.wait_for(
                        asyncio.shield(
                            agent_manager.apply_mcp_change(name, "remove")
                        ),
                        timeout=15.0,
                    )
                except asyncio.TimeoutError:
                    applied = False
                    error_message = (
                        "MCP unregister timed out (package removed; server will "
                        "clear on next reload)"
                    )
                    logger.warning(
                        "[mcp] apply_mcp_change after Hub uninstall timed out for '%s'",
                        name,
                    )
                except asyncio.CancelledError:
                    logger.warning(
                        "[mcp] apply_mcp_change after Hub uninstall CancelledError "
                        "for '%s'",
                        name,
                    )
                    raise
                except Exception as reload_exc:  # noqa: BLE001
                    applied = False
                    error_message = str(reload_exc)
                    logger.warning(
                        "[mcp] apply_mcp_change after Hub uninstall failed: %s",
                        reload_exc,
                    )
                try:
                    agent_manager.clear_mcp_credentials(name)
                except Exception as clear_exc:  # noqa: BLE001
                    logger.warning(
                        "[mcp] clear_mcp_credentials after Hub uninstall failed: %s",
                        clear_exc,
                    )
                try:
                    await agent_manager.refresh_skill_rails()
                except Exception as skill_exc:  # noqa: BLE001
                    logger.warning(
                        "[mcp] refresh_skill_rails after Hub uninstall failed: %s",
                        skill_exc,
                    )
            payload = {"type": "uninstalled", "item": item, "applied": applied}
            if error_message:
                payload["error"] = error_message
            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=True,
                payload=payload,
            )
        except (KeyError, ValueError) as exc:
            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=False,
                payload={"type": "uninstall_failed", "error": str(exc), "code": "MCP_NOT_FOUND"},
            )
        except Exception as exc:  # noqa: BLE001
            logger.exception("[AgentWebSocketServer] mcp.uninstall failed: %s", exc)
            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=False,
                payload={"type": "uninstall_failed", "error": str(exc), "code": "MCP_INTERNAL"},
            )
        wire = encode_agent_response_for_wire(resp, response_id=request.request_id)
        async with send_lock:
            await send_wire_payload(ws, wire)

    async def _run_mcp_connect_flow(
        self, name: str, *, rollback_on_probe_failure: bool = True
    ) -> dict[str, Any]:
        """Run the shared connect flow and return a frontend payload."""
        from jiuwenswarm.common.mcp_config import (
            PROBE_AUTH_REJECTED,
            classify_probe_failure,
            discard_probed_mcp,
        )
        from jiuwenswarm.server.runtime.mcp.registry import (
            connect_mcp,
            was_connect_cancelled,
        )

        item = await asyncio.to_thread(connect_mcp, name)
        if was_connect_cancelled(name):
            # User cancelled while connect_mcp was still running (slow CLI
            # install / auth step); cancel_connect already killed the pending
            # auth proc and rolled back any connecting record.
            logger.info("[mcp] connect '%s' cancelled by user", name)
            return {"type": "cancelled", "name": name}
        if isinstance(item, dict) and item.get("auth_required"):
            return {"type": "auth_required", **self._mask_sensitive_fields(item)}
        if isinstance(item, dict) and item.get("credentials_required"):
            # Required-token fields are metadata, not secrets.
            return {"type": "credentials_required", **item}
        # Confirm server-bearing MCPs are actually usable before connected.
        probe_ok, probe_reason = await self._agent_manager.probe_mcp_live_connection(name)
        # Cancel may land while the probe is in flight; cancel_connect already
        # rolled the record back, so a late result must not override it.
        if was_connect_cancelled(name):
            logger.info("[mcp] connect '%s' cancelled during probe", name)
            await discard_probed_mcp(name)
            return {"type": "cancelled", "name": name}
        if not probe_ok:
            logger.warning("[mcp] probe failed for '%s': %s", name, probe_reason)
            failure = classify_probe_failure(probe_reason)
            if rollback_on_probe_failure:
                try:
                    from jiuwenswarm.server.runtime.mcp.registry import (
                        rollback_failed_connect,
                    )
                    rollback_failed_connect(
                        name,
                        wipe_credentials=failure["code"] == PROBE_AUTH_REJECTED,
                    )
                except Exception as rollback_exc:  # noqa: BLE001
                    logger.warning(
                        "[mcp] rollback failed-probe entry '%s' failed: %s",
                        name, rollback_exc,
                    )
            return {"type": "connect_failed", **failure, "name": name}
        # Promote connecting state and sync skill-only credentials.
        try:
            from jiuwenswarm.server.runtime.mcp.state_store import (
                set_mcp_state,
            )
            set_mcp_state(name, state="connected")
        except Exception as flip_exc:  # noqa: BLE001
            logger.warning(
                "[mcp] flip connecting→connected after connect failed for '%s': %s",
                name, flip_exc,
            )
        try:
            self._agent_manager.sync_mcp_credentials()
        except Exception as sync_exc:  # noqa: BLE001
            logger.warning("[mcp] sync_mcp_credentials after connect failed: %s", sync_exc)
        return {
            "type": "connected",
            "name": name,
            "applied": True,
            "item": self._mask_sensitive_fields(item),
        }

    async def _handle_mcp_connect(
        self, ws: Any, request: AgentRequest, send_lock: asyncio.Lock
    ) -> None:
        """Handle ``mcp.connect``; CLI OAuth may return ``auth_required``."""
        from jiuwenswarm.server.runtime.mcp.registry import CliConnectError
        try:
            params = request.params or {}
            name = str(params.get("name", "")).strip()
            if not name:
                raise ValueError("mcp name is required")
            payload = await self._run_mcp_connect_flow(name)
            if payload.get("type") == "connect_failed":
                resp = AgentResponse(
                    request_id=request.request_id,
                    channel_id=request.channel_id,
                    ok=False,
                    payload=payload,
                )
            else:
                resp = AgentResponse(
                    request_id=request.request_id,
                    channel_id=request.channel_id,
                    ok=True,
                    payload=payload,
                )
        except KeyError as exc:
            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=False,
                payload={"type": "connect_failed", "error": str(exc), "code": "MCP_NOT_FOUND"},
            )
        except CliConnectError as exc:
            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=False,
                payload={
                    "type": "connect_failed",
                    "error": str(exc),
                    "code": exc.code,
                    "runtime": exc.runtime,
                    "install_cmd": exc.install_cmd,
                    "name": name,
                },
            )
        except ValueError as exc:
            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=False,
                payload={"type": "bad_request", "error": str(exc), "code": "MCP_BAD_REQUEST"},
            )
        except Exception as exc:  # noqa: BLE001
            logger.exception("[AgentWebSocketServer] mcp.connect failed: %s", exc)
            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=False,
                payload={"type": "internal_error", "error": str(exc), "code": "MCP_INTERNAL"},
            )
        wire = encode_agent_response_for_wire(resp, response_id=request.request_id)
        async with send_lock:
            await send_wire_payload(ws, wire)

    async def _handle_mcp_cancel_connect(
        self, ws: Any, request: AgentRequest, send_lock: asyncio.Lock
    ) -> None:
        """Handle ``mcp.cancel_connect``: abort an in-flight connect/auth flow.

        The user may mis-click or want to redo OAuth while a CLI MCP's
        ``mcp.wait_auth`` (or a slow ``mcp.connect``) is still holding the RPC
        open (up to 10 min). This marks the name cancelled so the poller /
        connect flow unwinds with a ``cancelled`` result, kills any pending
        authWaitForExit CLI proc, and rolls back the connecting state.json
        record. Idempotent — safe even when nothing is in flight. Because each
        incoming RPC is dispatched in its own task (the ws receive loop uses
        create_task), this runs concurrently with the hold-open wait_auth.
        """
        from jiuwenswarm.server.runtime.mcp.registry import cancel_connect
        try:
            params = request.params or {}
            name = str(params.get("name", "")).strip()
            if not name:
                raise ValueError("mcp name is required")
            payload = await asyncio.to_thread(cancel_connect, name)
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
                payload={"type": "bad_request", "error": str(exc), "code": "MCP_BAD_REQUEST"},
            )
        except Exception as exc:  # noqa: BLE001
            logger.exception("[AgentWebSocketServer] mcp.cancel_connect failed: %s", exc)
            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=False,
                payload={"type": "internal_error", "error": str(exc), "code": "MCP_INTERNAL"},
            )
        wire = encode_agent_response_for_wire(resp, response_id=request.request_id)
        async with send_lock:
            await send_wire_payload(ws, wire)

    async def _handle_mcp_oauth_start(
        self, ws: Any, request: AgentRequest, send_lock: asyncio.Lock
    ) -> None:
        """Handle ``mcp.oauth.start`` for host-managed remote MCP OAuth.

        The frontend invokes this after ``mcp.connect`` returned the OAuth
        sentinel. The response carries the provider authorization URL; the
        same frontend then calls ``mcp.wait_auth``, which completes when the
        local HTTP callback exchanges the code and the live MCP probe passes.
        """
        from jiuwenswarm.server.runtime.mcp.oauth_flow import (
            McpOAuthError,
            start_oauth_flow,
        )
        name = ""
        try:
            params = request.params or {}
            name = str(params.get("name", "")).strip()
            if not name:
                raise ValueError("mcp name is required")
            callback_url = str(params.get("callback_url", "")).strip()
            if not callback_url:
                raise ValueError("callback_url is required")
            item = await asyncio.to_thread(start_oauth_flow, name, callback_url)
            payload = {"type": "auth_required", "name": name, **self._mask_sensitive_fields(item)}
            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=True,
                payload=payload,
            )
        except McpOAuthError as exc:
            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=False,
                payload={
                    "type": "connect_failed",
                    "name": name,
                    "error": str(exc),
                    "code": "MCP_AUTH_FAILED",
                },
            )
        except ValueError as exc:
            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=False,
                payload={"type": "bad_request", "error": str(exc), "code": "MCP_BAD_REQUEST"},
            )
        except Exception as exc:  # noqa: BLE001
            logger.exception("[AgentWebSocketServer] mcp.oauth.start failed: %s", exc)
            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=False,
                payload={"type": "internal_error", "error": str(exc), "code": "MCP_INTERNAL"},
            )
        wire = encode_agent_response_for_wire(resp, response_id=request.request_id)
        async with send_lock:
            await send_wire_payload(ws, wire)

    async def _handle_mcp_wait_auth(
        self, ws: Any, request: AgentRequest, send_lock: asyncio.Lock
    ) -> None:
        """Handle ``mcp.wait_auth`` RPC: hold-open poll for CLI OAuth completion.

        After ``mcp.connect`` returned ``auth_required`` (the frontend opened
        the browser when ``auth_url`` was non-empty), the frontend sends this
        RPC which polls :func:`complete_cli_auth` (via :meth:`_await_cli_auth`)
        until the user finishes OAuth in the browser, then returns the single
        ``connected``/``auth_failed`` response. Holds the RPC open for minutes;
        the frontend shows a "connecting…" spinner while waiting.
        """
        from jiuwenswarm.server.runtime.mcp.oauth_flow import is_host_oauth_mcp
        from jiuwenswarm.server.runtime.mcp.registry import CliConnectError
        try:
            params = request.params or {}
            name = str(params.get("name", "")).strip()
            if not name:
                raise ValueError("mcp name is required")
            step_index = int(params.get("step_index", 0) or 0)
            if is_host_oauth_mcp(name):
                result = await self._await_host_oauth_auth(name)
            else:
                result = await self._await_cli_auth(name, step_index)
            if result.get("type") == "auth_failed":
                resp = AgentResponse(
                    request_id=request.request_id,
                    channel_id=request.channel_id,
                    ok=False,
                    payload={"type": "connect_failed", "name": name,
                             "error": str(result.get("error", "")),
                             "code": result.get("code") or "MCP_AUTH_FAILED"},
                )
            else:
                resp = AgentResponse(
                    request_id=request.request_id,
                    channel_id=request.channel_id,
                    ok=True,
                    payload=result,
                )
        except CliConnectError as exc:
            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=False,
                payload={
                    "type": "connect_failed",
                    "error": str(exc),
                    "code": exc.code,
                    "runtime": exc.runtime,
                    "install_cmd": exc.install_cmd,
                    "name": name,
                },
            )
        except ValueError as exc:
            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=False,
                payload={"type": "bad_request", "error": str(exc), "code": "MCP_BAD_REQUEST"},
            )
        except Exception as exc:  # noqa: BLE001
            logger.exception("[AgentWebSocketServer] mcp.wait_auth failed: %s", exc)
            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=False,
                payload={"type": "internal_error", "error": str(exc), "code": "MCP_INTERNAL"},
            )
        wire = encode_agent_response_for_wire(resp, response_id=request.request_id)
        async with send_lock:
            await send_wire_payload(ws, wire)

    async def _handle_mcp_disconnect(
        self, ws: Any, request: AgentRequest, send_lock: asyncio.Lock
    ) -> None:
        """Handle ``mcp.disconnect`` RPC: remove from config + reload."""
        try:
            from jiuwenswarm.server.runtime.mcp.registry import disconnect_mcp
            params = request.params or {}
            name = str(params.get("name", "")).strip()
            if not name:
                raise ValueError("mcp name is required")
            removed = await asyncio.to_thread(disconnect_mcp, name)
            applied = True
            error_message = ""
            try:
                # Phase-2: targeted unregister (no full reload). SSE/HTTP MCP
                # removal can raise "Attempted to exit cancel scope in a
                # different task" (openjiuwen closes the client TaskGroup from
                # the wrong task) — that propagates as CancelledError and tears
                # down this handler before it can reply. Shield + timeout so the
                # state.json change (already done above) still lands and the
                # frontend gets a response; the MCP server process is torn down
                # by the agent's next reload even if this call fails.
                await asyncio.wait_for(
                    asyncio.shield(self._agent_manager.apply_mcp_change(name, "remove")),
                    timeout=15.0,
                )
            except asyncio.TimeoutError:
                applied = False
                error_message = "MCP unregister timed out (state updated; server will clear on next reload)"
                logger.warning("[mcp] apply_mcp_change after disconnect timed out for '%s'", name)
            except asyncio.CancelledError:
                # apply_mcp_change runs inside asyncio.shield, so an inner
                # SSE cancel-scope error cannot surface here as a
                # CancelledError (shield absorbs it). The only way this
                # except fires is the *outer* request being cancelled (ws
                # disconnect) — propagate it so the request unwinds cleanly
                # instead of dragging through clear/refresh and sending a
                # response to a dead socket.
                logger.warning(
                    "[mcp] apply_mcp_change after disconnect CancelledError for '%s'", name
                )
                raise
            except Exception as reload_exc:  # noqa: BLE001
                applied = False
                error_message = str(reload_exc)
                logger.warning("[mcp] apply_mcp_change after disconnect failed: %s", reload_exc)
            # Clear this MCP's token env vars from the agent process so a
            # disconnected skill-only MCP's token doesn't linger.
            try:
                self._agent_manager.clear_mcp_credentials(name)
            except Exception as clear_exc:  # noqa: BLE001
                logger.warning("[mcp] clear_mcp_credentials after disconnect failed: %s", clear_exc)
            # disconnect uninstalled the bundled skills + unregistered the dir;
            # reload SkillUseRail so the agent stops seeing those skills.
            try:
                await self._agent_manager.refresh_skill_rails()
            except Exception as skill_exc:  # noqa: BLE001
                logger.warning("[mcp] refresh_skill_rails after disconnect failed: %s", skill_exc)
            payload = {
                "type": "disconnected",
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
        except KeyError as exc:
            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=False,
                payload={"type": "disconnect_failed", "error": str(exc), "code": "MCP_NOT_FOUND"},
            )
        except ValueError as exc:
            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=False,
                payload={"type": "bad_request", "error": str(exc), "code": "MCP_BAD_REQUEST"},
            )
        except Exception as exc:  # noqa: BLE001
            logger.exception("[AgentWebSocketServer] mcp.disconnect failed: %s", exc)
            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=False,
                payload={"type": "internal_error", "error": str(exc), "code": "MCP_INTERNAL"},
            )
        wire = encode_agent_response_for_wire(resp, response_id=request.request_id)
        async with send_lock:
            await send_wire_payload(ws, wire)

    async def _finalize_cli_auth(self, name: str, item: dict[str, Any]) -> dict[str, Any]:
        """Run the post-auth side-effects for a CLI MCP connect.

        Auth is done; skills were installed during registry ``_finalize_cli``.
        Syncs MCP tokens into os.environ so bundled skill scripts (BashTool
        inherits os.environ) see their token env vars, then promotes
        connecting → connected. The MCP is NOT loaded into the agent here —
        session-level enable is driven by the ``mcp`` field on chat.send (see
        reconcile_session_mcp). Returns a payload dict for the push signal.
        """
        try:
            from jiuwenswarm.server.runtime.mcp.state_store import (
                set_mcp_state,
            )
            set_mcp_state(name, state="connected")
        except Exception as flip_exc:  # noqa: BLE001
            logger.warning(
                "[mcp] flip connecting→connected after CLI auth failed for '%s': %s",
                name, flip_exc,
            )
        try:
            self._agent_manager.sync_mcp_credentials()
        except Exception as sync_exc:  # noqa: BLE001
            logger.warning("[mcp] sync_mcp_credentials after CLI auth failed: %s", sync_exc)
        return {
            "type": "connected",
            "name": name,
            "applied": True,
            "item": self._mask_sensitive_fields(item),
        }

    async def _await_cli_auth(
        self, name: str, step_index: int,
        *, max_attempts: int = 200, delay: float = 3.0,
    ) -> dict[str, Any]:
        """Poll a CLI MCP's auth status until authenticated, returning the result.

        Called inline by :meth:`_handle_mcp_connect` after ``connect_mcp``
        returns an ``auth_required`` sentinel (the CLI process already opened
        the browser). This holds the RPC open — the frontend shows a
        "connecting…" spinner — and loops :func:`complete_cli_auth` until the
        user finishes OAuth, then runs the post-auth side-effects and returns
        a ``connected`` payload (or ``auth_failed`` on timeout/error) for the
        handler to send as the single RPC response. No push channel needed.

        Multi-step CLIs (e.g. feishu: config init → auth login): when a step
        completes and the next needs user action, ``complete_cli_auth`` returns
        ``auth_required=True`` with the new ``step_index``; we adopt it as
        ``cur_step`` so the next poll queries the new step — otherwise the
        poller would re-query the old step forever (a real dead-loop on
        multi-step CLIs).

        Only CLI MCPs reach here (form A/B/D return ``auth_required=False`` or
        ``credentials_required`` from :func:`connect_mcp`; only
        ``itype == "cli"`` calls ``_connect_cli`` which can return the
        ``auth_required`` sentinel). No form A/B/D path triggers this loop.
        """
        from jiuwenswarm.server.runtime.mcp.registry import (
            CliConnectError,
            complete_cli_auth,
            was_connect_cancelled,
        )

        cur_step = max(0, int(step_index))
        last_output = ""
        try:
            for attempt in range(max_attempts):
                if was_connect_cancelled(name):
                    # User clicked cancel on the auth modal: unwind the
                    # hold-open RPC with a cancelled result instead of polling
                    # until the 10-min timeout. cancel_connect already killed
                    # the pending auth proc and rolled back any connecting
                    # record.
                    logger.info("[mcp] _await_cli_auth '%s' cancelled by user", name)
                    return {"type": "cancelled", "name": name}
                item = await asyncio.to_thread(complete_cli_auth, name, cur_step)
                if not isinstance(item, dict):
                    raise ValueError(f"complete_cli_auth returned non-dict: {item!r}")
                if item.get("auth_required"):
                    # Still pending — either the user hasn't finished in the
                    # browser, or a step just completed and the next step needs
                    # action. Adopt the authoritative step_index so we don't
                    # loop on a stale step (dead-loop guard).
                    new_step = item.get("step_index")
                    if isinstance(new_step, (int, float)):
                        cur_step = max(cur_step, int(new_step))
                    last_output = str(item.get("output") or item.get("matched") or "")[:300]
                    logger.debug(
                        "[mcp] _await_cli_auth '%s' still pending (attempt %d/%d, step %d): %s",
                        name, attempt + 1, max_attempts, cur_step, last_output[:200],
                    )
                    await asyncio.sleep(delay)
                    continue
                # Authenticated — re-check the cancel flag: the user may have
                # cancelled between this poll and the auth completing, or the
                # auth proc finished at the same moment the cancel landed.
                if was_connect_cancelled(name):
                    logger.info(
                        "[mcp] _await_cli_auth '%s' cancelled after auth completed", name,
                    )
                    return {"type": "cancelled", "name": name}
                # Finalize and return the connected payload.
                return await self._finalize_cli_auth(name, item)
            # Exhausted retries (~10 min) — return a failure so the handler can
            # surface it. Include the last status output so a misaligned
            # statusMatch (e.g. dingtalk's CLI status JSON not matching
            # cli.json's statusMatch keys) is diagnosable from the error.
            logger.warning(
                "[mcp] _await_cli_auth '%s' timed out after %d attempts (~%.0f min). "
                "last status output: %s",
                name, max_attempts, max_attempts * delay / 60, last_output,
            )
            timeout_error = "Authorization timed out. Retry connect."
            if last_output:
                timeout_error = f"{timeout_error} (last status: {last_output})"
            return {"type": "auth_failed", "name": name, "error": timeout_error}
        except CliConnectError:
            # Re-raise so _handle_mcp_wait_auth's except CliConnectError can
            # surface the structured code; otherwise the generic except below
            # flattens it into an auth_failed string, dropping code/runtime.
            raise
        except Exception as exc:  # noqa: BLE001
            logger.exception("[AgentWebSocketServer] _await_cli_auth '%s' failed: %s", name, exc)
            return {"type": "auth_failed", "name": name, "error": str(exc)}

    async def _await_host_oauth_auth(
        self, name: str, *, max_attempts: int = 200, delay: float = 1.0
    ) -> dict[str, Any]:
        """Poll locally stored OAuth credentials until the loopback callback lands."""
        from jiuwenswarm.common.mcp_config import (
            PROBE_AUTH_REJECTED,
            classify_probe_failure,
            discard_probed_mcp,
        )
        from jiuwenswarm.server.runtime.mcp.oauth_flow import load_oauth_credentials
        from jiuwenswarm.server.runtime.mcp.registry import (
            complete_host_oauth_auth,
            was_connect_cancelled,
        )

        for _attempt in range(max_attempts):
            if was_connect_cancelled(name):
                logger.info("[mcp] host OAuth '%s' cancelled by user", name)
                return {"type": "cancelled", "name": name}
            credentials = await asyncio.to_thread(load_oauth_credentials, name)
            if credentials is not None:
                item = await asyncio.to_thread(complete_host_oauth_auth, name)
                probe_ok, probe_reason = await self._agent_manager.probe_mcp_live_connection(name)
                # Cancel may land during auth completion or the probe;
                # cancel_connect already rolled the record back.
                if was_connect_cancelled(name):
                    logger.info("[mcp] host OAuth '%s' cancelled during probe", name)
                    await discard_probed_mcp(name)
                    return {"type": "cancelled", "name": name}
                if not probe_ok:
                    logger.warning(
                        "[mcp] host OAuth probe failed for '%s': %s", name, probe_reason,
                    )
                    failure = classify_probe_failure(probe_reason)
                    try:
                        from jiuwenswarm.server.runtime.mcp.registry import (
                            rollback_failed_connect,
                        )
                        rollback_failed_connect(
                            name,
                            wipe_credentials=failure["code"] == PROBE_AUTH_REJECTED,
                        )
                    except Exception as rollback_exc:  # noqa: BLE001
                        logger.warning(
                            "[mcp] rollback failed host-OAuth probe '%s': %s",
                            name, rollback_exc,
                        )
                    return {
                        "type": "auth_failed",
                        "name": name,
                        "error": failure["error"],
                        "code": failure["code"],
                    }
                try:
                    from jiuwenswarm.server.runtime.mcp.state_store import (
                        set_mcp_state,
                    )
                    set_mcp_state(name, state="connected")
                except Exception as flip_exc:  # noqa: BLE001
                    logger.warning(
                        "[mcp] flip host-OAuth '%s' connected failed: %s", name, flip_exc
                    )
                try:
                    self._agent_manager.sync_mcp_credentials()
                except Exception as sync_exc:  # noqa: BLE001
                    logger.warning("[mcp] sync credentials after host OAuth failed: %s", sync_exc)
                return {
                    "type": "connected",
                    "name": name,
                    "applied": True,
                    "item": self._mask_sensitive_fields(item),
                }
            await asyncio.sleep(delay)
        return {
            "type": "auth_failed",
            "name": name,
            "error": "Authorization timed out. Retry connect.",
        }

    async def _handle_mcp_register_custom(
        self, ws: Any, request: AgentRequest, send_lock: asyncio.Lock
    ) -> None:
        """Handle ``mcp.register_custom`` RPC: write a user-defined MCP server config.

        Only persists the definition to state.json (state=registered) and returns
        immediately; the frontend follows up with ``mcp.connect`` to actually
        activate it. Editing an already-connected custom MCP removes the old live
        instance so the new config takes effect on connect.
        """
        from jiuwenswarm.server.runtime.mcp.registry import McpRegistryError
        try:
            from jiuwenswarm.server.runtime.mcp.registry import register_custom_mcp
            params = request.params or {}
            name = str(params.get("name", "")).strip()
            if not name:
                raise ValueError("mcp name is required")
            config = {k: v for k, v in params.items() if k != "name"}
            entry = await asyncio.to_thread(register_custom_mcp, name, config)
            was_connected = bool(entry.pop("was_connected", False))
            # Edit of a connected instance: remove the old live server so the
            # new config (just persisted as state=registered) takes effect on
            # the frontend's follow-up mcp.connect. Failure here is non-fatal —
            # the old instance also drops on the next agent reload.
            if was_connected:
                try:
                    await self._agent_manager.apply_mcp_change(name, "remove")
                except Exception as reload_exc:  # noqa: BLE001
                    logger.warning(
                        "[mcp] remove old instance after register_custom '%s' failed: %s",
                        name, reload_exc,
                    )
            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=True,
                payload={
                    "type": "registered",
                    "name": name,
                    "item": self._mask_sensitive_fields(entry),
                },
            )
        except McpRegistryError as exc:
            # Classifiable registry failure (e.g. name collides with a builtin
            # package). Surface code so the frontend shows an actionable hint
            # ("name taken by a builtin, rename") instead of a generic bad_request.
            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=False,
                payload={"type": "bad_request", "error": str(exc), "code": exc.code, "name": name},
            )
        except ValueError as exc:
            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=False,
                payload={"type": "bad_request", "error": str(exc), "code": "MCP_BAD_REQUEST"},
            )
        except Exception as exc:  # noqa: BLE001
            logger.exception("[AgentWebSocketServer] mcp.register_custom failed: %s", exc)
            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=False,
                payload={"type": "internal_error", "error": str(exc), "code": "MCP_INTERNAL"},
            )
        wire = encode_agent_response_for_wire(resp, response_id=request.request_id)
        async with send_lock:
            await send_wire_payload(ws, wire)

    async def _handle_mcp_delete_custom(
        self, ws: Any, request: AgentRequest, send_lock: asyncio.Lock
    ) -> None:
        """Handle ``mcp.delete_custom``: terminal teardown of a custom MCP."""
        try:
            from jiuwenswarm.server.runtime.mcp.registry import delete_custom_mcp
            params = request.params or {}
            name = str(params.get("name", "")).strip()
            if not name:
                raise ValueError("mcp name is required")
            # Clear env vars first — delete_custom_mcp wipes the credential
            # file + state record, and after that _mcp_env_keys returns [] so
            # the token would leak in os.environ. Clearing BEFORE the wipe
            # means the CredentialStore still has the keys to read.
            try:
                self._agent_manager.clear_mcp_credentials(name)
            except Exception as clear_exc:  # noqa: BLE001
                logger.warning("[mcp] clear_mcp_credentials before delete failed: %s", clear_exc)
            removed = await asyncio.to_thread(delete_custom_mcp, name)
            was_connected = bool(removed.get("was_connected", False))
            applied = True
            error_message = ""
            if was_connected:
                try:
                    await asyncio.wait_for(
                        asyncio.shield(self._agent_manager.apply_mcp_change(name, "remove")),
                        timeout=15.0,
                    )
                except asyncio.TimeoutError:
                    applied = False
                    error_message = "MCP unregister timed out (state deleted; server will clear on next reload)"
                    logger.warning("[mcp] apply_mcp_change after delete timed out for '%s'", name)
                except asyncio.CancelledError:
                    logger.warning("[mcp] apply_mcp_change after delete CancelledError for '%s'", name)
                    raise  # outer ws-disconnect — don't reply to a dead socket
                except Exception as reload_exc:  # noqa: BLE001
                    applied = False
                    error_message = str(reload_exc)
                    logger.warning("[mcp] apply_mcp_change after delete failed: %s", reload_exc)
            try:
                await self._agent_manager.refresh_skill_rails()
            except Exception as skill_exc:  # noqa: BLE001
                logger.warning("[mcp] refresh_skill_rails after delete failed: %s", skill_exc)
            payload = {
                "type": "deleted",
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
        except KeyError as exc:
            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=False,
                payload={"type": "delete_failed", "error": str(exc), "code": "MCP_NOT_FOUND"},
            )
        except ValueError as exc:
            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=False,
                payload={"type": "bad_request", "error": str(exc), "code": "MCP_BAD_REQUEST"},
            )
        except Exception as exc:  # noqa: BLE001
            logger.exception("[AgentWebSocketServer] mcp.delete_custom failed: %s", exc)
            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=False,
                payload={"type": "internal_error", "error": str(exc), "code": "MCP_INTERNAL"},
            )
        wire = encode_agent_response_for_wire(resp, response_id=request.request_id)
        async with send_lock:
            await send_wire_payload(ws, wire)

    async def _handle_mcp_save_credentials(
        self, ws: Any, request: AgentRequest, send_lock: asyncio.Lock
    ) -> None:
        """Handle ``mcp.save_credentials`` RPC: persist user-supplied tokens.

        Form B connectors (tianyancha/gildata/gmail/jira...) declare ``${VAR}``
        placeholders in mcp.json; the user fills the values via a frontend
        prompt, which calls this RPC. Tokens are stored in the local
        CredentialStore (never returned in the response). Does NOT reload —
        the caller follows up with ``mcp.connect`` to actually register.
        """
        try:
            from jiuwenswarm.server.runtime.mcp.registry import save_mcp_credentials
            params = request.params or {}
            name = str(params.get("name", "")).strip()
            if not name:
                raise ValueError("mcp name is required")
            tokens = params.get("tokens") or {}
            if not isinstance(tokens, dict) or not tokens:
                raise ValueError("tokens (non-empty dict) is required")
            result = await asyncio.to_thread(save_mcp_credentials, name, tokens)
            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=True,
                payload={"type": "credentials_saved", "name": name, "saved_keys": result.get("saved_keys", [])},
            )
        except ValueError as exc:
            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=False,
                payload={"type": "bad_request", "error": str(exc), "code": "MCP_BAD_REQUEST"},
            )
        except Exception as exc:  # noqa: BLE001
            logger.exception("[AgentWebSocketServer] mcp.save_credentials failed: %s", exc)
            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=False,
                payload={"type": "internal_error", "error": str(exc), "code": "MCP_INTERNAL"},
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

        当 ``sandbox.type=adx-environment`` 时仅允许 ``status`` (裸 ``/sandbox`` 查看
        enabled/runtime/mounts); 任意子指令一律拒绝。
        """
        params = request.params or {}
        sub = str(params.get("sub", "status")).strip().lower() or "status"
        channel_id = request.channel_id or "default"
        try:
            # 平台守卫: ``/sandbox`` 全家桶仅在 Linux 上可用。 放在 try 内部是
            # 故意的, 让 ValueError 命中下方 ``except ValueError`` 分支转成
            # ``SANDBOX_BAD_REQUEST`` 回执, 跟其它入参校验失败的处理一致。
            _require_sandbox_supported()
            endpoint = get_sandbox_endpoint()
            sandbox_type = str(endpoint.get("type") or "").strip().lower()
            if sandbox_type == "adx-environment":
                if sub != "status":
                    raise ValueError(
                        "sandbox.type=adx-environment: only /sandbox (view config) is "
                        "supported; subcommands are disabled"
                    )
                payload = build_adx_sandbox_status_view()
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
                    payload = {"files": dict(get_sandbox_runtime().get("files") or {})}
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
        # - policy_file 缺省 → "" (此处再回落到 DEFAULT_SANDBOX_POLICY_FILE)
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
        # - 未配置 → 回落到 DEFAULT_SANDBOX_POLICY_FILE (即 code-agent-policy.yaml),
        #   并在下方与 url/type 一起写回 config.yaml, 让重启后无需再走 fallback 路径。
        raw_policy = endpoint.get("policy_file") or ""
        effective_policy_file = raw_policy or DEFAULT_SANDBOX_POLICY_FILE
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
                f"{raw_policy or f'<default:{DEFAULT_SANDBOX_POLICY_FILE}>'!r})",
            )

        # 2. 解析 host:port 并 (internal 模式下) 完成端口分配。
        # external 模式: 直接用配置里的 url, 由用户保证 jiuwenbox 监听在此处。
        # internal 模式: 期望端口被占就换一个随机空闲端口, 不去探测占用方是谁。
        host, preferred_port = self._parse_sandbox_host_port(url)
        if startup_mode == "internal":
            port = self._allocate_internal_jiuwenbox_port(host, preferred_port)
            if port != preferred_port:
                # 端口换过, 同步刷新 url 以便后续落盘 / 透传给前端
                url = f"http://{host}:{port}"
                logger.info(
                    "[command.sandbox] jiuwenbox effective url changed to %s "
                    "(preferred port %d was busy)",
                    url,
                    preferred_port,
                )
        else:
            port = preferred_port

        api_token = resolve_sandbox_api_token(startup_mode=startup_mode)
        # Sync onto the agent-server process so provider HTTP clients /
        # hybrid-shell host orchestration inherit the same Bearer token.
        sync_sandbox_api_token_environ(api_token)

        # 3. 启动 / 健康检查本地 jiuwenbox; 失败直接报错
        ok = await self._jiuwenbox_runner.ensure_running(
            host=host,
            port=port,
            startup_mode=startup_mode,
            policy_path=policy_path,
            api_token=api_token,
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

            files_runtime: dict[str, Any] | None = None
            runtime = payload.get("runtime")
            if isinstance(runtime, dict):
                rt_files = runtime.get("files")
                if isinstance(rt_files, dict):
                    files_runtime = rt_files
            if files_runtime is None:
                files_in_payload = payload.get("files")
                if isinstance(files_in_payload, dict):
                    files_runtime = files_in_payload
            if files_runtime is None:
                files_runtime = get_sandbox_runtime().get("files") or {}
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

            policy_file = endpoint.get("policy_file") or DEFAULT_SANDBOX_POLICY_FILE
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
        from jiuwenswarm.server.sandbox.host_port import parse_sandbox_host_port

        return parse_sandbox_host_port(url)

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
            "[command.sandbox] preferred port %s:%d is busy; "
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
                    # Reserved test-only host for this mock command handler.
                    "remote_url": f"https://example.invalid/session/{session_id}",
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
                        "version": get_runtime_version(),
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
                from jiuwenswarm.common.agentos_runtime import is_agentos_runtime
                if is_agentos_runtime():
                    resp.payload["code_graph"] = resolve_status_code_graph(config, workspace_dir)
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
        from jiuwenswarm.server.handlers.ops import _reset_requested_browser_runtime_if_available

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
        import json as _json
        import re as _re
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

        from jiuwenswarm.server.runtime.agent_config_service import (
            AgentConfigService,
            CreateAgentParams,
        )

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

        from jiuwenswarm.server.runtime.agent_config_service import (
            AgentConfigService,
            UpdateAgentParams,
        )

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
            from jiuwenswarm.agents.harness.common.memory.config import (
                clear_config_cache,
            )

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

    async def _handle_auth_credentials_update(
        self, ws: Any, request: AgentRequest, send_lock: asyncio.Lock
    ) -> None:
        """Gateway 推回的登录模型凭据：续期后的新 token，或会话注销后的撤销。"""
        from jiuwenswarm.common.auth.login_credentials import apply_credential_update

        applied = apply_credential_update(request.params)
        resp = AgentResponse(
            request_id=request.request_id,
            channel_id=request.channel_id,
            ok=applied,
            payload={"applied": applied},
        )
        wire = encode_agent_response_for_wire(resp, response_id=request.request_id)
        async with send_lock:
            await send_wire_payload(ws, wire)

    async def _reload_after_config_save(
        self,
        updated_keys: Any = None,
        *,
        env_updates: dict[str, Any] | None = None,
        config_payload: dict[str, Any] | None = None,
        reload_options: dict[str, Any] | None = None,
    ) -> bool:
        """Apply a ConfigAdapter save to the agents in this process."""
        applied = await reload_runtime_after_config_save(
            self._agent_manager,
            updated_keys,
            env_updates=env_updates,
            config_payload=config_payload,
            reload_options=reload_options,
        )
        scopes = (reload_options or {}).get("reload_scopes") or []
        if applied and (not scopes or "model" in scopes):
            self._jiuwenmate_web.schedule_model_refresh(config_payload)
        return applied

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
            if isinstance(config_payload, dict) and "a4p" in config_payload:
                from jiuwenswarm.agents.harness.common.a4p.runtime import (
                    get_a4p_config,
                )

                # Gateway snapshots may predate an AgentServer-owned config RPC.
                config_payload = {**config_payload, "a4p": get_a4p_config()}
            agent_reload_scopes = {
                "model",
                "multimodal",
                "search",
                "team",
                "permissions",
                "agent_runtime",
            }
            should_reload_agents = not reload_scopes or bool(reload_scopes & agent_reload_scopes)

            # Model profiles are persisted by Gateway, but tokenizer artifacts
            # are owned by this AgentServer process. Submit the warm-up in the
            # background; context creation itself never downloads or waits.
            should_warm_tokenizers = True
            if reload_scopes:
                should_warm_tokenizers = "model" in reload_scopes
            if should_warm_tokenizers:
                self._schedule_tokenizer_warmup(
                    config_payload if isinstance(config_payload, dict) else get_config(),
                    reason="model config change",
                )

            # 模型配置变了就重探图像模态：同一个 (api_base, model_name) 背后可能已换
            # 端点 / 密钥 / 后端，旧结论不能留。跑在后台任务里——探针每个最多 5s，不该
            # 把 reload 响应拖在这里；这个 loop 活到进程结束，结论一定能落进缓存。
            should_refresh_image_modality = should_warm_tokenizers
            if should_refresh_image_modality:
                # 上一轮还没探完就又改了配置：旧结论已经作废，由统一调度入口
                # 取消旧任务（含启动预热轮）后再 reset 缓存并重探。
                self.schedule_image_modality_warmup(
                    reason="model config change",
                    reset_cache=True,
                )
            # 模型配置变更时刷新本进程的 Zen 免费模型缓存（与上方 image modality
            # 刷新同一 model scope）。开关在启动时关闭后，后台重试循环已退出；
            # 之后经 config.set 打开开关时，由 ConfigAdapter 或 models.zen_warm
            # 再 warm 一次。放后台任务执行——warm 自带超时且失败后自动调度后台
            # 重试，不阻塞 reload 响应。
            if should_refresh_image_modality:
                from jiuwenswarm.server.runtime.opencode_zen import warm_zen_free_models

                asyncio.create_task(
                    warm_zen_free_models(reason="agent.reload_config")
                )
            if should_reload_agents:
                # 企业配置源：失效本进程的企业配置缓存（模板实体 + 实例/模板行
                # TTL 缓存）——reload 只在处理进程做一次；存量 session 适配器走
                # stale 懒重载，而**新建会话**的首次企业加载不经过懒重载，必须
                # 能看到最新模板行（如动态 token 凭据热更），否则读到 600s TTL
                # 旧行（与 dev-stable 的 refresh_config_source 语义对齐）。
                from jiuwenswarm.enterprise.config.config_provider import refresh_config_source

                await refresh_config_source()
                await self._agent_manager.reload_agents_config(
                    config_payload,
                    env_overrides,
                    **reload_kwargs,
                )
                try:
                    from jiuwenswarm.agents.harness.team import (
                        stop_all_paused_team_session_runtimes_across_managers,
                    )

                    stopped = await stop_all_paused_team_session_runtimes_across_managers(
                        reason="agent.reload_config: ",
                    )
                    if stopped:
                        logger.info(
                            "[AgentWebSocketServer] stopped paused team runtimes after agent.reload_config: "
                            "count=%s request_id=%s reload_scopes=%s",
                            stopped,
                            request.request_id,
                            sorted(reload_scopes),
                        )
                except Exception as exc:  # noqa: BLE001 - cleanup must not reject config reload
                    logger.warning(
                        "[AgentWebSocketServer] failed to stop paused team runtimes after agent.reload_config: %s",
                        exc,
                    )

            payload = {"reloaded": True}
            if should_warm_tokenizers:
                payload["persistent_model_refresh"] = self._jiuwenmate_web.schedule_model_refresh(config_payload)
            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=True,
                payload=payload,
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

    def _recommendation_host_instance(self) -> Any:
        from jiuwenswarm.server.runtime.recommendation_host import RecommendationHost

        host = getattr(self, "_recommendation_host", None)
        if host is None:
            host = RecommendationHost()
            host.bind_push(self._push_recommendation_event)
            self._recommendation_host = host
        return host

    async def _start_recommendation_host(self) -> None:
        from jiuwenswarm.server.runtime.recommendation_host import (
            activate_recommendation_host,
        )

        try:
            host = self._recommendation_host_instance()
            activate_recommendation_host(host)
            await host.start()
        except Exception:  # noqa: BLE001 - recommendation must not block server start
            logger.warning(
                "[AgentWebSocketServer] recommendation host failed to start",
                exc_info=True,
            )

    async def _stop_recommendation_host(self) -> None:
        from jiuwenswarm.server.runtime.recommendation_host import (
            deactivate_recommendation_host,
        )

        host = getattr(self, "_recommendation_host", None)
        if host is None:
            return
        deactivate_recommendation_host(host)
        self._recommendation_host = None
        try:
            await host.shutdown()
        except Exception:  # noqa: BLE001 - recommendation must not block server stop
            logger.warning(
                "[AgentWebSocketServer] recommendation host failed to stop",
                exc_info=True,
            )

    async def _push_recommendation_event(self, event_type: str, payload: dict[str, Any]) -> None:
        body = dict(payload)
        body["event_type"] = event_type
        await self.send_push({
            "channel_id": "",
            "session_id": "",
            "payload": body,
        })

    async def _handle_recommendation(self, ws: Any, request: AgentRequest, send_lock: asyncio.Lock) -> None:
        params = dict(request.params) if isinstance(request.params, dict) else {}
        action = str(params.get("action") or "")
        result = await self._recommendation_host_instance().handle(
            action=action,
            params=params,
            session_id=str(request.session_id or ""),
            request_id=str(request.request_id or ""),
        )
        if result.ok:
            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=True,
                payload=dict(result.payload or {}),
                metadata=request.metadata,
            )
        else:
            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=False,
                payload={"error": result.error or "recommendation failed", "code": result.code or "BAD_REQUEST"},
                metadata=request.metadata,
            )
        wire = encode_agent_response_for_wire(resp, response_id=request.request_id)
        async with send_lock:
            await send_wire_payload(ws, wire)
        for event_type, event_payload in result.events:
            await self._push_recommendation_event(event_type, event_payload)

    async def send_push(self, msg) -> bool:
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
            wire = build_server_push_wire(msg)
        except Exception as e:
            logger.warning("[AgentWebSocketServer] send_push 编码失败: %s", e)
            return False

        delivered = False
        if self._current_ws is not None and self._current_send_lock is not None:
            try:
                async with self._current_send_lock:
                    sent_original = await send_wire_payload(self._current_ws, wire)
                if sent_original:
                    delivered = True
                else:
                    logger.warning(
                        "[AgentWebSocketServer] send_push 内容过大已降级为错误帧: channel_id=%s",
                        msg.get("channel_id", ""),
                    )
            except Exception as e:
                logger.warning("[AgentWebSocketServer] send_push WS 失败: %s", e)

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

    def _reset_push_no_gateway_warning(self) -> None:
        suppressed = getattr(self, "_push_no_gateway_suppressed", 0)
        if suppressed:
            logger.info(
                "[AgentWebSocketServer] Gateway 连接已恢复，此前 %d 条 send_push 失败告警已省略",
                suppressed,
            )
        self._push_no_gateway_suppressed = 0
        self._push_no_gateway_warned_at = None

    def get_agent(self):
        """获取 default agent 实例（向后兼容）."""
        return self._agent_manager.get_agent_nowait()

    def get_agent_manager(self) -> AgentManager:
        """获取 AgentManager 实例."""
        return self._agent_manager

    def get_group_service(self):
        """Return the lazily initialized group management service."""
        from jiuwenswarm.server.runtime.group_service import GroupService

        service = self._group_service
        if service is None:
            service = self._group_service = GroupService(self._execution_runtime())
        return service

    def get_runtime(self) -> AgentRuntime:
        """Return the transport-independent Runtime owned by AgentServer."""
        return self._runtime

    @staticmethod
    def get_conversation_history(
        session_id: str,
        page_idx: int,
        *,
        subagent_id: str | None = None,
    ) -> dict[str, Any] | None:
        from jiuwenswarm.server.control.history_service import load_history_page

        return load_history_page(session_id, page_idx, subagent_id=subagent_id)

    @staticmethod
    def get_conversation_history_cursor(
        session_id: str,
        cursor: str | None,
        *,
        limit: int = _HISTORY_PAGE_SIZE,
        subagent_id: str | None = None,
    ) -> dict[str, Any]:
        if not isinstance(session_id, str) or not session_id.strip():
            raise InvalidHistoryCursor("session_id is required")
        if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= _HISTORY_PAGE_SIZE:
            raise InvalidHistoryCursor(
                f"history limit must be between 1 and {_HISTORY_PAGE_SIZE}"
            )
        normalized_subagent_id = (
            subagent_id.strip()
            if isinstance(subagent_id, str) and subagent_id.strip()
            else None
        )
        result = read_history_cursor_page(
            session_id.strip(),
            cursor=cursor,
            limit=limit,
            is_restorable=_is_restorable_history_record,
            subagent_id=normalized_subagent_id,
        )
        if normalized_subagent_id:
            result["subagent_id"] = normalized_subagent_id
        return result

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
            from jiuwenswarm.server.handlers.acp_session import (
                ACP_SESSION_EXTENSION,
                native_acp_session_response,
            )

            if request.channel_id == "acp" and isinstance(params.get(ACP_SESSION_EXTENSION), dict):
                payload = await native_acp_session_response(self._execution_runtime(), request)
                resp = AgentResponse(
                    request_id=request.request_id, channel_id=request.channel_id,
                    ok=True, payload=payload,
                )
                wire = encode_agent_response_for_wire(resp, response_id=request.request_id)
                async with send_lock:
                    await send_wire_payload(ws, wire)
                return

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
        self,
        ws: Any,
        request: AgentRequest,
        send_lock: asyncio.Lock,
    ) -> None:
        """Translate ``session.create`` between WebSocket wire and Runtime."""
        operation = "session.create"
        logger.info(
            "[AgentServer] %s: request_id=%s",
            operation,
            request.request_id,
        )

        runtime = None
        prepared = None
        response_delivered = False

        async def abort_prepared(
            primary_error: BaseException | None,
        ) -> None:
            if runtime is None:
                return
            if prepared is None:
                return
            if prepared.state is not SessionProvisionState.PREPARED:
                return
            try:
                await runtime.abort_session_provision(prepared)
            except asyncio.CancelledError:
                if primary_error is None:
                    raise
                logger.warning(
                    "[AgentServer] session.create abort was cancelled while "
                    "preserving %s",
                    type(primary_error).__name__,
                )
            except Exception as abort_error:  # noqa: BLE001
                logger.warning(
                    "[AgentServer] session.create abort failed while preserving %s: %s",
                    (
                        type(primary_error).__name__
                        if primary_error is not None
                        else "normal completion"
                    ),
                    abort_error,
                )

        try:
            channel_id = request.channel_id or "default"
            params = request.params if isinstance(request.params, dict) else {}
            persist_session_supplied = "persist_session" in params
            raw_persist_session = params.get("persist_session", False)
            if not isinstance(raw_persist_session, bool):
                raise SessionProvisionError(
                    "persist_session must be a boolean",
                    code="BAD_REQUEST",
                )

            if "moa_enabled" in params and not isinstance(params["moa_enabled"], bool):
                raise SessionProvisionError("moa_enabled must be a boolean", code="BAD_REQUEST")

            explicit_work_mode_marker = params.get("_work_mode_explicit")
            requested = params.get("session_id")
            requested_session_id = (
                requested.strip() if isinstance(requested, str) else ""
            )
            if requested_session_id and str(channel_id).strip().lower() == "tui":
                logger.warning(
                    "[AgentServer] TUI supplied session_id via session.create; "
                    "bypassing prewarm compatibility path: session_id=%s",
                    requested_session_id,
                )

            runtime = self._execution_runtime()
            await runtime.start()
            prepared = await runtime.prepare_session_create(
                SessionCreateInput(
                    channel_id=channel_id,
                    requested_session_id=requested_session_id or None,
                    previous_session_id=str(
                        params.get("previous_session_id") or ""
                    ).strip(),
                    create_token=str(params.get("create_token") or "").strip(),
                    permissions_profile=params.get("permissions_profile"),
                    persist_session=raw_persist_session,
                    persist_session_supplied=persist_session_supplied,
                    mode=params.get("mode", "agent"),
                    previous_mode=params.get("previous_mode"),
                    is_swarm=bool(params.get("is_swarm")),
                    team_hint=bool(params.get("team")),
                    project_id=params.get("project_id", ""),
                    project_dir=params.get("project_dir", ""),
                    cwd=params.get("cwd", ""),
                    work_mode=params.get("work_mode"),
                    work_mode_explicit=(
                        explicit_work_mode_marker
                        if isinstance(explicit_work_mode_marker, bool)
                        else None
                    ),
                    title=params.get("title", ""),
                    user_id=str(
                        getattr(request, "user_id", "")
                        or params.get("user_id", "")
                        or ""
                    ).strip(),
                    model_name=str(params.get("model_name") or "").strip(),
                    model_selection=params.get("model_selection"),
                    model_mode=params.get("model_mode"),
                    moa_enabled=params.get("moa_enabled"),
                    cron_id=str(params.get("cron_id") or "").strip(),
                    client_app=str(params.get("client_app") or "").strip(),
                    execution_profile=params.get("execution_profile", "default"),
                    role_instructions=params.get("role_instructions", ""),
                    npc_team=params.get("npc_team"),
                    role_tools=params.get("tools"),
                    npc_session=params.get("npc_session", False),
                )
            )
            params.pop("_work_mode_explicit", None)
            result = prepared.result

            # Preserve the established mutation visible to in-process callers.
            params["project_id"] = result.project_id
            params["project_dir"] = result.project_dir
            params["work_mode"] = result.work_mode
            params["mode"] = result.canonical_mode

            payload = {
                "sessionId": result.session_id,
                "session_id": result.session_id,
                "projectId": result.project_id,
                "projectDir": result.project_dir,
                "workMode": result.work_mode,
                "persist_session": result.persist_session,
                "moa_enabled": result.moa_enabled,
                "prewarm_hit": result.prewarm_hit,
                "prewarm_status": result.prewarm_status,
            }
            if result.permission_selection is not None:
                payload["permission_selection"] = result.permission_selection
            if result.session_equipment is not None:
                payload["session_equipment"] = result.session_equipment
            if result.execution_profile != "default":
                payload["execution_profile"] = result.execution_profile
                payload["mode"] = result.canonical_mode
            if result.npc_session:
                payload["npc_session"] = True
            if result.explicit_id_compatibility:
                payload.update(
                    {
                        "created": result.created,
                        "mode": result.canonical_mode,
                    }
                )

            response = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=True,
                payload=payload,
            )
            wire = encode_agent_response_for_wire(
                response,
                response_id=request.request_id,
            )
            async with send_lock:
                if not await send_wire_payload(ws, wire):
                    raise RuntimeError("session provision result was not delivered")
            response_delivered = True

            await runtime.commit_session_provision(
                prepared,
                timing=SessionProvisionCommitTiming.AFTER_RESULT_DELIVERY,
                context=SessionProvisionCommitContext(
                    foreground_scope_id=str(params.get("view_id") or f"ws:{id(ws)}")
                ),
            )
            logger.info(
                "[AgentServer] %s completed: session_id=%s",
                operation,
                result.session_id,
            )
        except SessionProvisionError as error:
            logger.warning("[AgentServer] %s rejected: %s", operation, error)
            await abort_prepared(error)
            if response_delivered:
                return
            payload = {"error": str(error)}
            if error.code is not None:
                payload["code"] = error.code
            response = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=False,
                payload=payload,
            )
            wire = encode_agent_response_for_wire(
                response,
                response_id=request.request_id,
            )
            async with send_lock:
                await send_wire_payload(ws, wire)
        except Exception as error:
            logger.exception("[AgentServer] %s failed: %s", operation, error)
            await abort_prepared(error)
            if response_delivered:
                return
            response = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=False,
                payload={"error": str(error)},
            )
            wire = encode_agent_response_for_wire(
                response,
                response_id=request.request_id,
            )
            async with send_lock:
                await send_wire_payload(ws, wire)
        finally:
            await abort_prepared(sys.exception())

    async def _handle_session_fork(
            self, ws: Any, request: AgentRequest, send_lock: asyncio.Lock
    ) -> None:
        """Translate ``session.fork`` between WebSocket wire and Runtime.

        Args:
            ws: WebSocket connection.
            request: AgentRequest with source_session_id, target_session_id, title.
            send_lock: Send lock.
        """
        logger.info(
            "[AgentServer] session.fork: request_id=%s", request.request_id
        )

        runtime = None
        prepared = None
        try:
            params = request.params if isinstance(request.params, dict) else {}
            if "side_conversation" in params:
                raise SessionProvisionError(
                    "side_conversation is no longer supported",
                    code="BAD_REQUEST",
                )
            source = str(params.get("source_session_id") or "").strip()
            target = str(params.get("target_session_id") or "").strip()
            fork_title = str(params.get("title") or "").strip()
            equipment_override = params.get("session_equipment_override")
            if equipment_override is not None and not isinstance(equipment_override, dict):
                raise SessionProvisionError(
                    "session_equipment_override must be an object",
                    code="BAD_REQUEST",
                )
            fork_point = params.get("fork_point")
            if not isinstance(fork_point, dict):
                fork_point = {}
            channel_id = request.channel_id or "default"

            if not source:
                raise SessionProvisionError(
                    "source_session_id is required",
                    code="BAD_REQUEST",
                )

            runtime = self._execution_runtime()
            await runtime.start()
            prepared = await runtime.prepare_session_fork(
                SessionForkInput(
                    channel_id=channel_id,
                    source_session_id=source,
                    target_session_id=target or None,
                    title=fork_title,
                    cutoff_message_id=str(
                        fork_point.get("message_id") or ""
                    ).strip(),
                    cutoff_role=str(fork_point.get("role") or "").strip(),
                    cutoff_content=str(fork_point.get("content") or ""),
                    cutoff_timestamp=fork_point.get("timestamp"),
                    session_equipment_override=equipment_override,
                )
            )
            result = await runtime.commit_session_provision(
                prepared,
                timing=SessionProvisionCommitTiming.BEFORE_RESULT_DELIVERY,
            )

            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=True,
                payload={
                    "session_id": result.session_id,
                    "source_session_id": result.source_session_id,
                    "title": result.title,
                    "moa_enabled": result.moa_enabled,
                },
            )
            wire = encode_agent_response_for_wire(
                resp, response_id=request.request_id
            )
            async with send_lock:
                await send_wire_payload(ws, wire)

            logger.info(
                "[AgentServer] session.fork completed: source=%s target=%s title=%s",
                source,
                result.session_id,
                result.title,
            )

        except SessionProvisionError as e:
            logger.warning("[AgentServer] session.fork rejected: %s", e)
            payload = {"error": str(e)}
            if e.code is not None:
                payload["code"] = e.code
            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=False,
                payload=payload,
            )
            wire = encode_agent_response_for_wire(
                resp, response_id=request.request_id
            )
            async with send_lock:
                await send_wire_payload(ws, wire)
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
        finally:
            if (
                runtime is not None
                and prepared is not None
                and prepared.state is SessionProvisionState.PREPARED
            ):
                primary_error = sys.exception()
                try:
                    await runtime.abort_session_provision(prepared)
                except asyncio.CancelledError:
                    if primary_error is None:
                        raise
                    logger.warning(
                        "[AgentServer] session.fork abort was cancelled while "
                        "preserving %s",
                        type(primary_error).__name__,
                    )
                except Exception as abort_exc:  # noqa: BLE001
                    logger.warning(
                        "[AgentServer] session.fork abort failed: %s",
                        abort_exc,
                    )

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

    async def handle_acp_tool_response_for_test(
            self,
            ws: Any,
            request: AgentRequest,
            send_lock: asyncio.Lock,
    ) -> None:
        """Public test helper that delegates to ACP tool-response handling."""
        await self._handle_acp_tool_response(ws, request, send_lock)

    # ------------------------------------------------------------------
    # RSI 优化平台分发（B2）：统一走 RsiAgentServerHandlers（服务域/推送见 rsi 包）
    # ------------------------------------------------------------------

    async def _handle_rsi_request(
        self, ws: Any, request: AgentRequest, send_lock: asyncio.Lock
    ) -> None:
        """Handle any rsi.* unary method (including Harness installation).

        Builds the RSI service context lazily (one per server process) and
        wires:
        - harness_refs 快照提供方 = RSI active version, then controlled generic fallback;
        - send_push 包装 = ``self.send_push``（E2A server_push，零改动）。
        """
        try:
            handlers = self._get_rsi_handlers()
            # Production handlers expose ``handle_async`` because Harness
            # installation awaits the DeepAgent load chain.  Keep a small
            # compatibility fallback for injected/test handler objects that
            # only implement the original synchronous ``handle`` method.
            handle_async = getattr(handlers, "handle_async", None)
            if callable(handle_async):
                result = handle_async(request)
            else:
                result = handlers.handle(request)
            if inspect.isawaitable(result):
                result = await result
            if result.get("ok"):
                resp = AgentResponse(
                    request_id=request.request_id,
                    channel_id=request.channel_id,
                    ok=True,
                    payload=result.get("payload"),
                )
            else:
                resp = AgentResponse(
                    request_id=request.request_id,
                    channel_id=request.channel_id,
                    ok=False,
                    payload={
                        "error": str(result.get("error") or "rsi request failed"),
                        "code": str(result.get("code") or "INTERNAL_ERROR"),
                    },
                )
        except Exception as exc:
            logger.exception("[AgentServer] rsi request failed: %s", exc)
            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=False,
                payload={"error": str(exc), "code": "INTERNAL_ERROR"},
            )

        wire = encode_agent_response_for_wire(resp, response_id=request.request_id)
        async with send_lock:
            await send_wire_payload(ws, wire)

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

        wire = encode_agent_response_for_wire(resp, response_id=request.request_id)
        async with send_lock:
            await send_wire_payload(ws, wire)

    def _get_trajectory_host(self) -> Any:
        """Lazily build the trajectory read host once."""
        if getattr(self, "_trajectory_host", None) is None:
            from jiuwenswarm.server.trajectory.host import TrajectoryHost

            self._trajectory_host = TrajectoryHost()
        return self._trajectory_host

    async def _handle_trajectory_request(
        self, ws: Any, request: AgentRequest, send_lock: asyncio.Lock
    ) -> None:
        """Answer one ``trajectory.*`` read proxied by the Gateway."""
        try:
            resp = await self._get_trajectory_host().handle(request)
        except Exception as exc:
            logger.exception("[AgentServer] trajectory request failed: %s", exc)
            resp = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=False,
                payload={
                    "error": "trajectory query failed",
                    "code": "TRAJECTORY_QUERY_FAILED",
                    "status": 500,
                },
            )

        wire = encode_agent_response_for_wire(resp, response_id=request.request_id)
        async with send_lock:
            await send_wire_payload(ws, wire)

    def _get_rsi_handlers(self):
        """Lazily construct the RSI service context + AgentServer handlers once."""
        if self._rsi_handlers is not None:
            return self._rsi_handlers
        from jiuwenswarm.agents.harness.common.rsi import build_rsi_service_context
        from jiuwenswarm.server.rsi import RsiAgentServerHandlers

        provider_mode = os.environ.get("RSI_PROVIDER_MODE", "").strip().lower()
        if not provider_mode:
            provider_mode = (
                "mock"
                if os.environ.get("RSI_USE_MOCK_PROVIDER", "").strip().lower() == "true"
                else "real"
            )
        # Both modes materialize task-private datasets, model configs, and the
        # Validation profile. Mock mode alone may omit a source Harness because
        # its provider does not execute or publish a real Harness package.
        context = build_rsi_service_context(
            None,
            enable_harness_materialization=True,
            allow_missing_harness=(provider_mode == "mock"),
        )
        if provider_mode == "mock":
            from jiuwenswarm.agents.harness.common.rsi.provider_factory import (
                build_rsi_adapters,
            )

            context.register_adapters(
                build_rsi_adapters(
                    context.tasks_root,
                    mode="mock",
                    model_resolver=self._resolve_model,
                )
            )
        else:
            harness_provider = getattr(self, "_rsi_harness_provider", None)
            if harness_provider is None:
                from jiuwenswarm.agents.harness.common.rsi.harness_provider import (
                    HarnessProvider,
                )

                harness_provider = HarnessProvider(
                    context.tasks_root,
                    model_resolver=context.model_resolver,
                )
                self._rsi_harness_provider = harness_provider
            from jiuwenswarm.agents.harness.common.rsi.provider_factory import (
                build_rsi_adapters,
            )

            context.register_adapters(
                build_rsi_adapters(
                    context.tasks_root,
                    mode="real",
                    model_resolver=self._resolve_model,
                )
            )
            context.register_harness_provider(harness_provider)
        context.bind_harness_installer(self._agent_manager)
        handlers = RsiAgentServerHandlers(
            context,
            send_push=self.send_push,
            harness_refs_provider=(
                None if provider_mode == "mock" else self._rsi_harness_refs_provider
            ),
            default_channel_id="web",
        )
        self._rsi_handlers = handlers
        return handlers

    @staticmethod
    def _rsi_harness_refs_provider(params: dict[str, Any] | None = None) -> str | None:
        """Resolve an explicit installed Plugin, or use the active Harness.

        ``package_id`` uses the same Plugin registry as chat. Omitting it keeps
        the existing baseline fallback; ``harness_id`` remains a legacy registry
        selector. Arbitrary browser-supplied paths are not resolved here.
        """
        from jiuwenswarm.agents.harness.common.rsi.context import get_rsi_workspace_root
        from jiuwenswarm.agents.harness.common.rsi.harness_activation import (
            RsiHarnessActivationStore,
            resolve_native_harness_baseline,
        )
        from jiuwenswarm.common.utils import (
            get_user_workspace_dir as current_workspace_dir,
        )
        requested_id = str(
            (params or {}).get("package_id") or ""
        ).strip()
        if requested_id:
            from jiuwenswarm.agents.harness.common.rsi.errors import RsiInvalidHarness
            from jiuwenswarm.server.runtime import (
                extension_package_manager as equipment,
            )

            # Resolve the existing package selector through the same registry
            # as chat.send. Never silently replace an explicit selection by H0.
            try:
                if not equipment.is_plugin_allowed(requested_id):
                    raise ValueError(f"Plugin is not installed: {requested_id}")
                package = equipment.resolve_plugin_dir(requested_id)
                manifest = json.loads((package / "manifest.json").read_text(encoding="utf-8"))
                if manifest.get("mcps"):
                    raise ValueError("RSI isolated evaluation does not yet support Plugin MCP dependencies")
                return str(package.resolve())
            except (ValueError, OSError) as exc:
                raise RsiInvalidHarness(str(exc)) from exc
        try:
            active = RsiHarnessActivationStore(
                get_rsi_workspace_root() / "tasks"
            ).resolve_active_runtime_path()
            if active:
                return active
        except Exception as exc:
            logger.warning("[RSI] active Harness 定位失败，回退 generic registry: %s", exc)
        configured_harness_root = os.environ.get("RSI_HARNESS_ROOT", "").strip()
        harness_root = (
            Path(configured_harness_root).expanduser().resolve()
            if configured_harness_root
            else (Path(current_workspace_dir()) / "rsi" / "harness").resolve()
        )
        initial_refs = harness_root / "initial_harness_refs.yaml"
        if initial_refs.is_file():
            # This is a trusted baseline input.  RsiTaskMaterializer copies
            # the selected package/ref into the task directory before the
            # engine sees it, so the external seed is never task output.
            return str(initial_refs)
        from jiuwenswarm.agents.harness.common.auto_harness.service import (
            _HARNESS_PACKAGES_FILE,
        )
        try:
            data = {}
            if _HARNESS_PACKAGES_FILE.is_file():
                with _HARNESS_PACKAGES_FILE.open("r", encoding="utf-8") as fh:
                    data = json.load(fh)
            active_ids = data.get("active_package_ids") or []
            packages = data.get("packages") or []
            by_id = {str(p.get("id")): p for p in packages if isinstance(p, dict)}
            legacy_id = str((params or {}).get("harness_id") or "").strip()
            for package_id in ([legacy_id] if legacy_id else active_ids):
                package = by_id.get(str(package_id))
                if not package:
                    continue
                runtime_path = str(package.get("runtime_path") or "")
                if runtime_path and Path(runtime_path).expanduser().is_dir():
                    # openjiuwen's epoch checkpoint composes retained changes
                    # by copying the referenced role directory.  Prefer the
                    # package root; load_plugin also accepts this directory.
                    return str(Path(runtime_path).expanduser().resolve())
                config_path = str(package.get("config_path") or "")
                if config_path and Path(config_path).expanduser().is_file():
                    return str(Path(config_path).expanduser().resolve())
        except Exception as exc:
            logger.warning("[RSI] harness refs 定位失败: %s", exc)
        baseline = resolve_native_harness_baseline()
        if baseline is not None:
            logger.info("[RSI] No active Harness found; using native Agent baseline")
            return str(baseline)
        return None


    async def _handle_harness_packages_get(
        self, ws: Any, request: AgentRequest, send_lock: asyncio.Lock
    ) -> None:
        """Handle harness.packages.get request - retrieve packages info."""
        try:
            service = create_auto_harness_service(rail=None, agent=None)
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
            service = create_auto_harness_service(rail=None, agent=None)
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

            service = create_auto_harness_service(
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

            service = create_auto_harness_service(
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

            service = create_auto_harness_service(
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

    @staticmethod
    def _annotate_model_error(payload: dict, session_id: Optional[str]) -> None:
        if payload.get("code"):
            return
        try:
            from jiuwenswarm.common.auth.apig import classify_model_error
            from jiuwenswarm.common.auth.login_credentials import (
                session_uses_login_model,
            )

            code = classify_model_error(
                str(payload.get("error") or ""),
                login_model=session_uses_login_model(session_id),
            )
        except Exception:  # noqa: BLE001 — 分类失败不该影响错误本身的上报
            return
        if code:
            payload["code"] = code
            payload["upstream"] = True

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

    def reset_model_cache(self) -> None:
        """清空模型缓存,下次 _resolve_model 触发懒重建。

        供 Zen 免费模型就绪回调使用:预热异步化后首个请求可能早于 Zen 拉取
        完成构建不含 Zen 条目的缓存(一次性、不自动重建),就绪后清空即可让
        重建带上 Zen 免费模型及占位符默认模型的 Zen 兜底。
        """
        if self._model_cache:
            self._model_cache.clear()
        self._default_model = None

    def _build_model_cache(self) -> None:
        """Build model cache from jiuwenswarm config.yaml (reuse interface_deep logic)."""
        # Use the same model building function as interface_deep
        from jiuwenswarm.server.runtime.agent_adapter.interface_deep import (
            build_model_from_entry,
        )

        config = get_config()

        # Build from models.defaults list
        # 用 get_available_models：配置的模型 + 登录后自动获得的模型都要能选中
        for entry in get_available_models(config):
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

        # 追加 Opencode Zen 免费模型（内存态，不入 config.yaml）。
        # 这些模型可被 _resolve_model 按名解析，但 _default_model 保持上面的用户自配模型。
        try:
            from jiuwenswarm.server.runtime.opencode_zen import (
                get_zen_free_model_entries,
            )
            for zent in get_zen_free_model_entries():
                zmcc = zent.get("model_client_config") or {}
                zname = zmcc.get("model_name", "")
                if zname and zname not in self._model_cache:
                    self._model_cache[zname] = build_model_from_entry(
                        zmcc, zent.get("model_config_obj") or {}
                    )
        except Exception:
            logger.debug(
                "[AgentServer] append zen free models to cache failed",
                exc_info=True,
            )

        # 首次启动兜底：默认模型仍为 .env 占位符时，改选 Zen 免费模型（如
        # DeepSeek V4 Flash）作为默认，避免把占位模型发往厂商。仅内存态生效。
        if self._default_model is not None:
            try:
                from jiuwenswarm.common.model_config_validation import (
                    is_placeholder_model_entry,
                    model_client_config_view,
                )
                from jiuwenswarm.server.runtime.opencode_zen import (
                    get_zen_default_free_model_entry,
                )
                if is_placeholder_model_entry(
                    model_client_config_view(self._default_model.model_client_config)
                ):
                    zen_default = get_zen_default_free_model_entry()
                    if zen_default is not None:
                        zmcc = zen_default["model_client_config"]
                        zname = zmcc["model_name"]
                        self._model_cache[zname] = build_model_from_entry(
                            zmcc, zen_default.get("model_config_obj") or {}
                        )
                        self._default_model = self._model_cache[zname]
                        logger.info(
                            "[AgentServer] default model is placeholder; "
                            "fallback to zen free model=%s",
                            zname,
                        )
            except Exception:
                logger.debug(
                    "[AgentServer] fallback default to zen free model failed",
                    exc_info=True,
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
                self._scheduler_service = create_auto_harness_service(None, agent=None)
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
