# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""普通斜杠命令。MCP 和沙箱仍留在 WebSocket 类里。"""

from __future__ import annotations

import asyncio
import datetime as _dt
import logging
import os
import time
import uuid
from dataclasses import dataclass, field
from typing import Any

from agent_gateway.common.mode_matrix import deprecate_mode, is_team_mode

from jiuwenswarm.common.config import get_config, get_default_models, get_mcp_servers
from jiuwenswarm.common.model_config_validation import is_placeholder_api_base
from jiuwenswarm.common.schema.agent import AgentResponse
from jiuwenswarm.common.paths import get_config_file
from jiuwenswarm.common.utils import mask_sensitive
from jiuwenswarm.common.version import __version__
from jiuwenswarm.enterprise.edition import is_enterprise
from jiuwenswarm.runtime.request import resolve_agent_request_mode, resolve_request_project_dir
from jiuwenswarm.server.context import RequestContext
from jiuwenswarm.server.runtime.session.compression_progress import (
    build_compression_progress,
    get_compression_progress_bridge,
)
from jiuwenswarm.server.runtime.session.session_history import (
    append_compact_history_records,
    append_history_record,
)
from jiuwenswarm.server.runtime.session.session_metadata import get_all_sessions_metadata
from jiuwenswarm.server.utils.stream_utils import build_manual_compact_state
from jiuwenswarm.server.wire_truncate import (
    _WORKFLOW_AGENT_DEFAULT_LIMIT,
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
    _json_wire_size,
)

logger = logging.getLogger(__name__)


def resolve_status_code_graph(config: dict | None, workspace: str) -> dict[str, object]:
    """看代码图谱在不在。只问现成的管理器，不为了看状态去新建一个 Agent。"""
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
    except Exception as exc:  # noqa: BLE001
        return {"present": False, "state": "unavailable", "message": str(exc)}

_MANUAL_COMPACT_PROCESSOR_TYPES = [
    "MessageSummaryOffloader",
    "RoundLevelCompressor",
]

# 任务状态记录专用事件类型：只用于刷新后恢复压缩任务进度，
# 不进模型上下文（_build_context_messages_from_history 跳过未知事件），
# 也不作对话展示（前端 historyRestore 允许名单之外）。
_COMPACT_TASK_EVENT_TYPE = "context.compact_task"


@dataclass
class _CompactOperation:
    """One manual compact task kept in AgentServer memory (no database)."""

    operation_id: str
    session_id: str
    status: str = "accepted"
    result: str | None = None
    stats: dict[str, Any] | None = None
    error: str | None = None
    started_at: float = field(default_factory=time.time)
    progress: dict[str, Any] | None = None


def _compact_operation_key(request: Any) -> tuple[str, str]:
    """压缩任务登记键：租户 + 会话，避免多租户同进程同名 session 串扰。"""
    from jiuwenswarm.enterprise.tenant.tenant_identity import extract_tenant_key

    return (extract_tenant_key(request), request.session_id or "default")


# 每会话只保留最近一个任务；终态条目写入任务历史后按有界容量淘汰，
# 重启后登记丢失，查询按 lost 处理。
_COMPACT_OPERATIONS_MAX_ENTRIES = 1024
_COMPACT_OPERATIONS: dict[tuple[str, str], _CompactOperation] = {}
# 持有后台任务强引用，避免事件循环只弱引用导致任务被丢弃；完成后移除。
_COMPACT_TASKS: set[asyncio.Task[None]] = set()


def _store_compact_operation(
    operation_key: tuple[str, str],
    operation: _CompactOperation,
) -> None:
    """登记压缩任务；新会话条目超限时淘汰最早终态条目，进行中任务不淘汰。"""
    if operation_key not in _COMPACT_OPERATIONS:
        while len(_COMPACT_OPERATIONS) >= _COMPACT_OPERATIONS_MAX_ENTRIES:
            stale_key = next(
                (
                    key
                    for key, existing in _COMPACT_OPERATIONS.items()
                    if existing.status not in {"accepted", "running"}
                ),
                None,
            )
            if stale_key is None:
                break
            _COMPACT_OPERATIONS.pop(stale_key, None)
    _COMPACT_OPERATIONS[operation_key] = operation


def _on_compact_task_done(task: asyncio.Task[None]) -> None:
    _COMPACT_TASKS.discard(task)
    if task.cancelled():
        return
    exc = task.exception()
    if exc is not None:
        logger.error("[AgentWebSocketServer] command.compact task ended unexpectedly: %s", exc)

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


async def handle_command_workflows(ctx: RequestContext) -> None:
    """Handle command.workflows RPC — list summaries or get one workflow detail."""
    request = ctx.request
    from jiuwenswarm.server.management.workflow_reader import (
        existing_workflow_handler,
        restored_workflows,
    )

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

    workflow_handler = existing_workflow_handler(session_id)
    source = "live" if workflow_handler is not None else "checkpoint"
    detail_raw_bytes: int | None = None

    if workflow_handler is None:
        # No live handler (runtime not active / torn down by cancel-stop /
        # process restarted). Fall back to the persisted checkpoint so
        # historical / terminal runs stay queryable — but serve the same
        # cold-start view the runtime would build: a run the old process
        # left ``running`` gets no more events and must read as ``paused``
        # + ``recovered`` (buttons grey, advisory lists it), not as live.
        try:
            workflows = restored_workflows(session_id)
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
                detail_raw_bytes = _json_wire_size(match)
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
    included = (
        len(payload.get("workflows", []))
        if payload.get("action") == "list"
        else None
    )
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

    await ctx.sink.send_response(resp)


async def handle_command_add_dir(ctx: RequestContext) -> None:
    from jiuwenswarm.agents.harness.common.rails.permissions.permissions_persist import (
        persist_cli_trusted_directory,
    )

    request = ctx.request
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
        if persist.get("ok") is True and ctx.services.agent_manager.has_smart_permission_lifecycle(get_config()):
            ctx.services.agent_manager.schedule_permissions_reload()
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
    await ctx.sink.send_response(resp)


async def handle_command_chrome(ctx: RequestContext) -> None:
    request = ctx.request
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
    await ctx.sink.send_response(resp)


async def handle_command_compact(ctx: RequestContext) -> None:
    request = ctx.request
    # 异步任务仅企业版 web 生效（is_enterprise() 且 channel_id=="web"）；
    # 个人版网页、TUI/ACP 与 Gateway 内部调用保持现有同步响应。
    if is_enterprise() and (request.channel_id or "") == "web":
        await _submit_compact_operation(ctx)
        return
    try:
        payload = await _run_compact_core(ctx, ctx.services.agent_manager)
        resp = AgentResponse(
            request_id=request.request_id,
            channel_id=request.channel_id,
            ok=True,
            payload=payload,
        )
    except Exception as e:  # noqa: BLE001
        logger.exception("[AgentWebSocketServer] command.compact failed: %s", e)
        resp = AgentResponse(
            request_id=request.request_id,
            channel_id=request.channel_id,
            ok=False,
            payload={"error": str(e)},
        )
    await ctx.sink.send_response(resp)


async def _submit_compact_operation(ctx: RequestContext) -> None:
    """企业版 web 提交：登记内存任务并立即返回 operation_id；进行中重复提交幂等。"""
    request = ctx.request
    session_id = request.session_id or "default"
    operation_key = _compact_operation_key(request)
    params = request.params or {}
    try:
        operation = _COMPACT_OPERATIONS.get(operation_key)
        if operation is None or operation.status not in {"accepted", "running"}:
            operation = _CompactOperation(
                operation_id=f"cmp_{uuid.uuid4().hex}",
                session_id=session_id,
            )
            # 先写进行中记录再登记：落盘失败（如配额）时不留僵尸任务。
            from jiuwenswarm.server.runtime.session.history_io import run_history_io

            await run_history_io(
                append_history_record,
                session_id=session_id,
                request_id=request.request_id,
                channel_id=request.channel_id or "default",
                role="assistant",
                event_type=_COMPACT_TASK_EVENT_TYPE,
                content="",
                timestamp=_dt.datetime.now().timestamp(),
                extra={
                    "operation_id": operation.operation_id,
                    "status": "running",
                    "started_at": operation.started_at,
                    "tenant_key": operation_key[0],
                },
                mode=params.get("mode", "agent"),
                wait_for_write=True,
            )
            _store_compact_operation(operation_key, operation)
            # 在请求作用域内捕获租户 Manager：回包后 bind_request_tenant 会清掉
            # services 上的 scoped 槽位，后台任务不能再从 ctx.services 读。
            agent_manager = ctx.services.agent_manager
            task = asyncio.create_task(_run_compact_operation(ctx, operation, agent_manager))
            _COMPACT_TASKS.add(task)
            task.add_done_callback(_on_compact_task_done)
        resp = AgentResponse(
            request_id=request.request_id,
            channel_id=request.channel_id,
            ok=True,
            payload={"operation_id": operation.operation_id, "status": "accepted"},
        )
    except Exception as e:  # noqa: BLE001
        logger.exception("[AgentWebSocketServer] command.compact submit failed: %s", e)
        resp = AgentResponse(
            request_id=request.request_id,
            channel_id=request.channel_id,
            ok=False,
            payload={"error": str(e)},
        )
    await ctx.sink.send_response(resp)


async def _run_compact_operation(
    ctx: RequestContext,
    operation: _CompactOperation,
    agent_manager: Any,
) -> None:
    """后台压缩：复用同步核心，终态写内存登记与任务状态 history 记录。"""
    request = ctx.request
    session_id = request.session_id or "default"
    params = request.params or {}
    tenant_key = _compact_operation_key(request)[0]
    operation.status = "running"
    terminal_extra: dict[str, Any]
    cancelled = False
    try:
        payload = await _run_compact_core(
            ctx,
            agent_manager,
            compact_operation=operation,
        )
        operation.status = "succeeded"
        operation.result = payload.get("result")
        operation.stats = payload.get("stats")
        terminal_extra = {
            "operation_id": operation.operation_id,
            "status": "succeeded",
            "result": operation.result,
            "stats": operation.stats,
            "tenant_key": tenant_key,
        }
    except asyncio.CancelledError:
        cancelled = True
        logger.warning(
            "[AgentWebSocketServer] command.compact task cancelled: %s",
            operation.operation_id,
        )
        operation.status = "failed"
        operation.error = "compaction cancelled"
        terminal_extra = {
            "operation_id": operation.operation_id,
            "status": "failed",
            "error": {"code": "INTERNAL_ERROR", "message": operation.error},
            "tenant_key": tenant_key,
        }
    except Exception as e:  # noqa: BLE001
        logger.exception("[AgentWebSocketServer] command.compact task failed: %s", e)
        operation.status = "failed"
        operation.error = str(e)
        terminal_extra = {
            "operation_id": operation.operation_id,
            "status": "failed",
            "error": {"code": "INTERNAL_ERROR", "message": str(e)},
            "tenant_key": tenant_key,
        }
    try:
        from jiuwenswarm.server.runtime.session.history_io import run_history_io

        await run_history_io(
            append_history_record,
            session_id=session_id,
            request_id=request.request_id,
            channel_id=request.channel_id or "default",
            role="assistant",
            event_type=_COMPACT_TASK_EVENT_TYPE,
            content="",
            timestamp=_dt.datetime.now().timestamp(),
            extra=terminal_extra,
            mode=params.get("mode", "agent"),
            wait_for_write=True,
        )
    except Exception:  # 终态已在内存登记；落盘失败不改变任务结果，只告警。
        logger.warning(
            "[AgentWebSocketServer] compact task terminal record append failed",
            exc_info=True,
        )
    if cancelled:
        raise asyncio.CancelledError


async def _compact_operation_from_history(
    request: Any,
    session_id: str,
    tenant_key: str,
    operation_id: str,
) -> dict[str, Any] | None:
    """Return the persisted terminal state of the same operation, if any."""
    if not operation_id:
        return None
    from jiuwenswarm.enterprise.tenant.tenant_identity import bind_control_tenant
    from jiuwenswarm.server.runtime.session.session_history import (
        read_session_history_records,
    )

    def _read_records() -> list[dict[str, Any]]:
        with bind_control_tenant(request):
            return read_session_history_records(session_id)

    try:
        records = await asyncio.to_thread(_read_records)
    except Exception:  # noqa: BLE001 - status query degrades to lost
        logger.warning(
            "[AgentWebSocketServer] compact task history read failed: "
            "session_id=%s operation_id=%s",
            session_id,
            operation_id,
            exc_info=True,
        )
        return None
    for record in reversed(records):
        if not isinstance(record, dict):
            continue
        if record.get("event_type") != _COMPACT_TASK_EVENT_TYPE:
            continue
        if str(record.get("operation_id") or "") != operation_id:
            continue
        if str(record.get("tenant_key") or "") != tenant_key:
            continue
        status = record.get("status")
        if status == "succeeded":
            return {
                "operation_id": operation_id,
                "status": "succeeded",
                "result": record.get("result"),
                "stats": record.get("stats"),
            }
        if status == "failed":
            error = record.get("error")
            return {
                "operation_id": operation_id,
                "status": "failed",
                "error": dict(error) if isinstance(error, dict) else {"code": "INTERNAL_ERROR"},
            }
    return None


async def handle_command_compact_status(ctx: RequestContext) -> None:
    """查询压缩任务状态；重启或未知 operation_id 返回 failed 且 reason=lost。"""
    request = ctx.request
    params = request.params or {}
    session_id = request.session_id or "default"
    operation_id = str(params.get("operation_id") or "").strip()
    operation_key = _compact_operation_key(request)
    operation = _COMPACT_OPERATIONS.get(operation_key)
    payload: dict[str, Any]
    if operation is None or operation.operation_id != operation_id:
        history_payload = await _compact_operation_from_history(
            request,
            session_id,
            operation_key[0],
            operation_id,
        )
        payload = history_payload or {
            "operation_id": operation_id,
            "status": "failed",
            "reason": "lost",
            "error": {"code": "INTERNAL_ERROR"},
        }
    elif operation.status == "succeeded":
        payload = {
            "operation_id": operation.operation_id,
            "status": "succeeded",
            "result": operation.result,
            "stats": operation.stats,
        }
    elif operation.status == "failed":
        payload = {
            "operation_id": operation.operation_id,
            "status": "failed",
            "error": {"code": "INTERNAL_ERROR", "message": operation.error},
        }
    else:
        payload = {
            "operation_id": operation.operation_id,
            "status": operation.status,
            "started_at": operation.started_at,
            **({"progress": operation.progress} if operation.progress is not None else {}),
        }
    resp = AgentResponse(
        request_id=request.request_id,
        channel_id=request.channel_id,
        ok=True,
        payload=payload,
    )
    await ctx.sink.send_response(resp)


async def _run_compact_core(
    ctx: RequestContext,
    agent_manager: Any,
    *,
    compact_operation: _CompactOperation | None = None,
) -> dict[str, Any]:
    """手动压缩核心流程（同步响应与企业版后台任务共用），失败抛异常。"""
    request = ctx.request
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
    session_id = request.session_id or "default"
    params = request.params or {}

    channel_id = request.channel_id or "default"
    mode, sub_mode, canonical_mode = resolve_agent_request_mode(params.get("mode", "agent"))
    agent_mode = "agent" if mode == "auto_harness" else mode
    # 同 command.btw：先按 session_id 找承载会话的 agent，按 mode 兜底会命中影子 agent。
    agent = agent_manager.get_agent_for_session_nowait(
        channel_id=channel_id,
        session_id=session_id,
    )
    if agent is None:
        agent = await agent_manager.get_agent(
            channel_id=channel_id,
            mode=agent_mode,
            project_dir=resolve_request_project_dir(request),
            sub_mode=sub_mode,
            request=request,
        )

    if agent is None:
        raise ValueError("Failed to get agent")

    # compress_context delegates to the session-scoped child adapter; building the
    # root DeepAgent here would bypass request-bound enterprise bootstrap.
    # 手动压缩发生在 agent turn 之外，本无录制中的 root span，compaction.completed
    # 轨迹事件会因 ContextCompressionObservabilityBridge 找不到 parent 而被丢弃。
    # 与 chat 流式路径一致，先同步 observability 再开一个 run root span（session-keyed
    # registry），使压缩状态回调能解析到 parent，事件进入轨迹 v2 展示。
    # A config change makes this restart the trajectory runtime, which
    # joins writer threads; keep that off the event loop.
    await asyncio.to_thread(sync_agent_observability)
    execution_subject = None
    if is_team_mode(canonical_mode):
        from jiuwenswarm.server.runtime.agent_adapter.team_helpers import (
            ensure_team_agent_for_compaction,
        )

        team_agent = await ensure_team_agent_for_compaction(
            agent,
            session_id,
            channel_id=channel_id,
            mode=canonical_mode,
            request_id=request.request_id,
            request=request,
        )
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
    compact_op_id = (
        compact_operation.operation_id
        if compact_operation is not None
        else f"cmp_{uuid.uuid4().hex}"
    )

    async def _emit_manual_progress(progress_payload: dict[str, Any]) -> None:
        if compact_operation is not None:
            raw_progress = progress_payload.get("progress")
            if isinstance(raw_progress, dict):
                compact_operation.progress = dict(raw_progress)
        try:
            await ctx.services.send_push({
                "channel_id": channel_id,
                "session_id": session_id,
                "payload": progress_payload,
            })
        except Exception:  # noqa: BLE001 - progress push must not break /compact
            logger.debug(
                "[AgentWebSocketServer] manual compact progress push failed",
                exc_info=True,
            )

    try:
        async with get_compression_progress_bridge().manual_compact_scope(
            session_id=session_id,
            operation_id=compact_op_id,
            on_emit=_emit_manual_progress,
        ) as progress_sink:
            if compact_operation is not None:
                compact_operation.progress = build_compression_progress(
                    stage="preparing",
                    percent=5,
                    step_index=1,
                    total_steps=4,
                    expected_chars=progress_sink.expected_chars,
                    estimated=True,
                )
            result_data = await agent.compress_context(
                session_id=session_id,
                return_state=True,
                processor_types=_MANUAL_COMPACT_PROCESSOR_TYPES,
                request=request,
            )

            result = result_data.get("result")
            stats = result_data.get("stats")
            state = result_data.get("state") if isinstance(result_data.get("state"), dict) else {}
            if result != "compressed" and state.get("status") == "failed":
                raise RuntimeError(str(state.get("error") or "Context compaction failed"))
            summary = str(
                result_data.get("compact_summary")
                or state.get("compact_summary")
                or result_data.get("summary")
                or ""
            ).strip()

            if result == "compressed" and summary:
                if compact_operation is not None:
                    compact_operation.progress = build_compression_progress(
                        stage="committing",
                        percent=max(progress_sink.last_percent, 96),
                        step_index=4,
                        total_steps=4,
                        generated_chars=progress_sink.generated_chars,
                        expected_chars=progress_sink.expected_chars,
                        estimated=True,
                    )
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
                completed_payload = build_manual_compact_state(state, summary, stats)
                completed_payload["operation_id"] = compact_op_id
                completed_payload["progress"] = progress_sink.build_completed_progress(
                    before=state.get("before") if isinstance(state.get("before"), dict) else None,
                )
                if compact_operation is not None:
                    compact_operation.progress = dict(completed_payload["progress"])
                await ctx.services.send_push({
                    "channel_id": channel_id,
                    "session_id": session_id,
                    "payload": completed_payload,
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
                        await ctx.services.send_push({
                            "channel_id": channel_id,
                            "session_id": session_id,
                            "payload": usage_payload,
                        })

        return {
            "result": result,
            "stats": stats,
            **({"summary": summary} if summary else {}),
            **({"compact_summary": summary} if summary else {}),
        }
    finally:
        close_agent_run_span(
            _run_span,
            session_id=session_id,
            output=summary,
        )


async def handle_command_compact_partial(ctx: RequestContext) -> None:
    request = ctx.request
    try:
        session_id = request.session_id or "default"
        params = request.params or {}
        turn_index = int(params.get("turn_index", 0))
        direction = str(params.get("direction") or "from").strip()

        channel_id = request.channel_id or "default"
        mode, sub_mode, _ = resolve_agent_request_mode(params.get("mode", "agent"))
        agent_mode = "agent" if mode == "auto_harness" else mode
        agent = await ctx.services.agent_manager.get_agent(
            channel_id=channel_id,
            mode=agent_mode,
            project_dir=resolve_request_project_dir(request),
            sub_mode=sub_mode,
            request=request,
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
    await ctx.sink.send_response(resp)


async def handle_command_context(ctx: RequestContext) -> None:
    request = ctx.request
    try:
        session_id = request.session_id or "default"
        params = request.params or {}

        channel_id = request.channel_id or "default"
        mode, sub_mode, _ = resolve_agent_request_mode(params.get("mode", "agent"))
        agent_mode = "agent" if mode == "auto_harness" else mode
        agent = await ctx.services.agent_manager.get_agent(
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
    await ctx.sink.send_response(resp)


async def handle_command_recap(ctx: RequestContext) -> None:
    request = ctx.request
    """处理 /recap 命令：生成会话快速回顾（read-only，不修改历史）"""
    try:
        session_id = request.session_id or "default"
        params = request.params or {}
        channel_id = request.channel_id or "default"
        mode, sub_mode, canonical_mode = resolve_agent_request_mode(
            params.get("mode", "agent")
        )
        agent_mode = "agent" if mode == "auto_harness" else mode

        agent = await ctx.services.agent_manager.get_agent(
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
    await ctx.sink.send_response(resp)


async def handle_command_btw(ctx: RequestContext) -> None:
    request = ctx.request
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
            await ctx.sink.send_response(resp)
            return

        mode, sub_mode, _ = resolve_agent_request_mode(params.get("mode", "agent"))
        agent_mode = "agent" if mode == "auto_harness" else mode

        agent = ctx.services.agent_manager.get_agent_for_session_nowait(
            channel_id=channel_id,
            session_id=session_id,
        )
        if agent is None:
            agent = await ctx.services.agent_manager.get_agent(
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
    await ctx.sink.send_response(resp)


async def handle_command_diff(ctx: RequestContext) -> None:
    request = ctx.request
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
    await ctx.sink.send_response(resp)


async def handle_command_simplify(ctx: RequestContext) -> None:
    request = ctx.request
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
    await ctx.sink.send_response(resp)


async def handle_command_model(ctx: RequestContext) -> None:
    request = ctx.request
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
                    await ctx.services.agent_manager.reload_agents_config(None, env_updates)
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
    await ctx.sink.send_response(resp)


async def handle_command_resume(ctx: RequestContext) -> None:
    request = ctx.request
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
    await ctx.sink.send_response(resp)


async def handle_command_session(ctx: RequestContext) -> None:
    request = ctx.request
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
    await ctx.sink.send_response(resp)


async def handle_command_status(ctx: RequestContext) -> None:
    request = ctx.request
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
    await ctx.sink.send_response(resp)

