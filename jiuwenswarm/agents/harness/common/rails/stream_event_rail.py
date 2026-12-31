# Copyright (c) Huawei Technologies Co., Ltd. 2025. All rights reserved.

"""JiuSwarmStreamEventRail — Stream event emission, pause checks, context fix.

Migrated from JiuSwarmReActAgent:
  - _emit_tool_call / _emit_tool_result / _emit_todo_updated / _emit_context_usage
  - _fix_incomplete_tool_context
  - Pause checkpoint logic
"""
from __future__ import annotations

import asyncio
import copy
import json
import os
import re
from typing import Any, List, Optional

from openjiuwen.core.common.exception.errors import BaseError
from openjiuwen.core.context_engine.context.context_utils import ContextUtils
from openjiuwen.core.foundation.llm import (
    AssistantMessage,
    ToolMessage,
)
from openjiuwen.core.runner.callback import AbortError
from openjiuwen.core.session.agent import Session
from openjiuwen.core.session.checkpointer import CheckpointerFactory
from openjiuwen.core.session.stream import OutputSchema
from openjiuwen.core.single_agent.interrupt.state import RESUME_USER_INPUT_KEY
from openjiuwen.core.single_agent.rail.base import (
    AgentCallbackContext,
    InvokeInputs,
    ToolCallInputs,
)
from openjiuwen.harness.rails.base import DeepAgentRail
from openjiuwen.harness.rails.skills.skill_use_rail import get_current_skill_name
from openjiuwen.harness.tools import TodoListTool
from openjiuwen.harness.workspace.workspace import WorkspaceNode

from jiuwenswarm.agents.harness.common.rails.interrupt.interrupt_helpers import (
    convert_interactions_to_ask_user_question,
)
# 压缩心跳的 session 注入通道（检视「阻断」意见）：见 compaction_heartbeat 模块 docstring。
from jiuwenswarm.telemetry.enrichment.compaction_heartbeat import bind_heartbeat_session
from jiuwenswarm.agents.harness.common.rails.multimodal_image_state import (
    PROVIDED_IMAGE_PATHS_KEY,
    mark_native_images_sent,
    mark_provided_image_paths,
    native_images_sent,
    provided_image_paths,
    unsafe_image_paths,
)
from jiuwenswarm.agents.harness.common.rails.path_whitespace_fix import (
    WHITESPACE_FIX_TOOL_NAMES,
    build_whitespace_fix_notice,
    fix_whitespace_path_arguments,
)
from jiuwenswarm.agents.harness.common.rails.read_file_validation import (
    build_non_text_read_error,
    build_provided_image_read_error,
    build_unsafe_image_read_error,
    extract_path_from_arguments,
    extract_paths_from_arguments,
    handle_read_file_before_tool_call,
    is_image_file_path,
    is_non_text_file_path,
    is_read_file_tool,
    is_vision_tool,
    normalize_read_file_tool_outcome,
    reject_read_file,
    reject_vision_tool_for_native_image,
    vision_tool_targets_all_provided,
)
from jiuwenswarm.agents.harness.common.rails.symphony import (
    SymphonyToolStreamHandler,
)
from jiuwenswarm.agents.harness.common.rails.task_execution_rail import (
    SKILL_TURBO_OUTER_TODO_ACTIVE_EXTRA_KEY,
    SKILL_TURBO_OUTER_TODO_COMPLETED_BEFORE_EXTRA_KEY,
    SKILL_TURBO_OUTER_TODO_PENDING_EXTRA_KEY,
    is_todo_close_nudge,
)
from jiuwenswarm.agents.harness.common.rails.tool_result_normalize_rail import (
    PRE_NORMALIZE_RESULT_KEY,
)
from jiuwenswarm.agents.harness.common.tool_result_schema import (
    _envelope_structural_failure,
    _is_failure_payload,
    _nested_business_failure,
    business_failure_signal,
    clip_tool_text,
)
from jiuwenswarm.agents.harness.common.tools.todo_resume import (
    filter_todos_for_display,
    filter_todos_for_execution,
    get_todo_generation_token,
    has_active_todo_items,
    has_pending_step_resume,
    is_resume_user_query,
    snapshot_includes_persistent_todos,
)
from jiuwenswarm.common.todo_snapshot import (
    format_todos_for_frontend,
    versioned_todo_output,
)
from jiuwenswarm.common.tool_display import (
    build_tool_display_name,
    extract_call_goal,
    inject_call_goal_schema,
)
from jiuwenswarm.common.utils import fix_json_arguments, logger

# "todo"：flash 统一工具（单卡 action 分发，覆盖同一组引擎操作）
_TODO_TOOL_NAMES = frozenset(["todo_create", "todo_get", "todo_list", "todo_modify", "todo"])
_EARLY_CHECKPOINT_EXTRA_KEY = "_jiuwenswarm_early_checkpoint_done"
_WHITESPACE_PATH_FIXES_EXTRA_KEY = "_jiuwenswarm_whitespace_path_fixes"
_PROVIDED_IMAGE_PATHS_EXTRA_KEY = PROVIDED_IMAGE_PATHS_KEY
# 已按原文件重新出图的路径（invoke 级）：同一张图只允许重读一次，避免重复 base64。
_RE_READ_IMAGE_PATHS_EXTRA_KEY = "_jiuwenswarm_re_read_image_paths"
_EARLY_CHECKPOINT_ENV = "JIUWENCLAW_EARLY_CHECKPOINT"


def _early_checkpoint_disabled_by_env() -> bool:
    raw = (os.getenv(_EARLY_CHECKPOINT_ENV) or "").strip().lower()
    return raw in {"0", "false", "no", "off"}


# When TOOL_RESULT_DISPLAY_MAX_CHARS is unset, keep the historical emit cap for
# non-enterprise runs. Enterprise deploy normally sets the env (e.g. 500).
_DEFAULT_TOOL_RESULT_DISPLAY_MAX_CHARS = 60000
_TOOL_RESULT_DISPLAY_MAX_CHARS_LIMIT = 100_000

# DeepResearch 执行信封 schema_version（与 execution.EXECUTION_SCHEMA 对齐，
# 此处用字面量避免向 tools/deepresearch 反向 import 拉起整条 deepresearch 栈）。
_DEEPRESEARCH_EXECUTION_SCHEMA = "openjiuwen.deepresearch.execute.v1"


def _resolve_source_skill(session: Any = None) -> str:
    """Return active skill name for tool-call attribution, or empty string.

    Prefer session-backed binding (set by skill_tool); ContextVar alone does
    not propagate across tool execution contexts — same issue as skill_turbo
    request_metadata rebinding below.
    """
    try:
        name = get_current_skill_name(session)
    except Exception:
        logger.debug("resolve source_skill failed", exc_info=True)
        return ""
    return str(name or "").strip()


def _resolve_tool_result_display_max_chars() -> int:
    """Resolve streamed tool_result.result max chars.

    - env configured and valid -> use TOOL_RESULT_DISPLAY_MAX_CHARS
      (0 = no truncation; max 100000)
    - unset / invalid -> 60000 (legacy default in jiuwenswarm)
    """
    raw = os.getenv("TOOL_RESULT_DISPLAY_MAX_CHARS")
    if raw is None or str(raw).strip() == "":
        return _DEFAULT_TOOL_RESULT_DISPLAY_MAX_CHARS
    try:
        parsed = int(str(raw).strip())
    except (TypeError, ValueError):
        return _DEFAULT_TOOL_RESULT_DISPLAY_MAX_CHARS
    if parsed < 0 or parsed > _TOOL_RESULT_DISPLAY_MAX_CHARS_LIMIT:
        return _DEFAULT_TOOL_RESULT_DISPLAY_MAX_CHARS
    return parsed


def _deepresearch_completed_content(result: Any) -> str | None:
    """Return the deepresearch completed envelope's content, else None.

    Matches ``schema_version == openjiuwen.deepresearch.execute.v1`` +
    ``kind == "completed"`` with a string ``content``; falls back to None
    for any other shape so callers can default to ``str(result)``.
    """
    if not isinstance(result, dict):
        return None
    if result.get("schema_version") != _DEEPRESEARCH_EXECUTION_SCHEMA:
        return None
    if result.get("kind") != "completed":
        return None
    content = result.get("content")
    if not isinstance(content, str):
        return None
    return content


def _format_tool_result_for_stream(result: Any) -> str:
    if result is None:
        return ""
    text = _deepresearch_completed_content(result)
    if text is None and isinstance(result, dict):
        text = _tool_result_dict_text(result)
    if text is None:
        text = str(result)
    limit = _resolve_tool_result_display_max_chars()
    if limit == 0 or len(text) <= limit:
        return text
    return text[:limit]


def _tool_result_dict_text(result: dict) -> str | None:
    """dict 结果的帧展示文本（CR-6）。

    relay-claw 前端直接把 ``payload.result`` 作为工具卡片 detail，因此归一后的
    dict 不能退化为 ``str(dict)`` repr（单引号、display 与 data.content 重复、
    截断在半截 dict 处）。取值顺序与 ``render_tool_result_for_llm`` 同语义：
    display → error_message（失败态）→ data.content → 紧凑 JSON。
    """
    display = result.get("display")
    if isinstance(display, str) and display.strip():
        return display
    status = result.get("status")
    if isinstance(status, str) and status != "success":
        message = result.get("error_message")
        if isinstance(message, str) and message.strip():
            return message
    data = result.get("data")
    if isinstance(data, dict):
        content = data.get("content")
        if isinstance(content, str) and content.strip():
            return content
    view = result
    if isinstance(data, dict):
        # _flatten_data 把 data 业务键平铺到顶层且复用同一对象引用；整份 dump 会让
        # 大载荷出现两份。这里剔除与 data 同引用的平铺键（仅 JSON 兜底路径）。
        view = {
            key: value
            for key, value in result.items()
            if not (key in data and value is data[key])
        }
    try:
        return json.dumps(view, ensure_ascii=False, default=str)
    except (TypeError, ValueError):
        return None


def _structured_tool_result_payload(result: Any) -> Any | None:
    detailed_output = getattr(result, "detailed_output", None)
    if detailed_output is not None:
        return detailed_output
    if isinstance(result, (dict, list)):
        return result
    return None


# raw_output 是前端结构化渲染用的原对象；它不受 result 的 60000 字符截断
# 约束，必须单独设上限，否则超大结构化结果仍能把事件帧撑爆。结构化结果按
# UTF-8 字节数判断（WebSocket 预算按字节），并保留前端/计量侧依赖的契约键。
_MAX_RAW_OUTPUT_CHARS = 200_000
_MAX_RAW_OUTPUT_BYTES = 5 * 1024 * 1024
_MAX_RAW_OUTPUT_PRESERVED_VALUE_BYTES = 1 * 1024 * 1024
_RAW_OUTPUT_PRESERVE_KEYS = (
    "kind",
    "schema_version",
    "workflow_llm_token_usage",
    "mcp_app",
)


def _serialized_utf8_size(value: Any) -> int:
    try:
        return len(json.dumps(value, ensure_ascii=False, default=str).encode("utf-8"))
    except (TypeError, ValueError):
        return len(str(value).encode("utf-8", "replace"))


def _bound_raw_output(raw_output: Any) -> Any:
    """Bound ``raw_output`` so it cannot dominate the event frame.

    Strings keep head/tail. Structured payloads up to 5MB (UTF-8) pass through
    unchanged; larger ones become a summary that preserves the contract keys
    used by MCP App cards and deepresearch token accounting.
    """
    if raw_output is None:
        return None
    if isinstance(raw_output, str):
        return clip_tool_text(raw_output, _MAX_RAW_OUTPUT_CHARS)
    try:
        serialized = json.dumps(raw_output, ensure_ascii=False, default=str)
    except (TypeError, ValueError):
        serialized = str(raw_output)
    size = len(serialized.encode("utf-8"))
    if size <= _MAX_RAW_OUTPUT_BYTES:
        return raw_output
    summary: dict[str, Any] = {
        "_truncated": True,
        "_original_chars": len(serialized),
        "_preview": clip_tool_text(serialized, 2_000),
    }
    if isinstance(raw_output, dict):
        for key in _RAW_OUTPUT_PRESERVE_KEYS:
            if key not in raw_output:
                continue
            value = raw_output[key]
            if _serialized_utf8_size(value) <= _MAX_RAW_OUTPUT_PRESERVED_VALUE_BYTES:
                summary[key] = value
            else:
                summary[key] = {
                    "_truncated": True,
                    "_preview": clip_tool_text(str(value), 2_000),
                }
    return summary


def _parse_tool_call_arguments(tool_call: Any) -> dict[str, Any]:
    raw_args = getattr(tool_call, "arguments", None) if tool_call else None
    if isinstance(raw_args, dict):
        return raw_args
    if isinstance(raw_args, str):
        try:
            parsed = json.loads(raw_args)
        except (TypeError, ValueError):
            return {}
        return parsed if isinstance(parsed, dict) else {}
    return {}


def extract_tool_interrupt(value: Any) -> Any | None:
    """Find a tool interrupt in wrapped exception chains without looping.

    Class-name matching intentionally supports exceptions crossing duplicated
    SDK import boundaries, where ``isinstance`` can be false for equivalent
    ToolInterruptException classes.
    """
    pending = [value]
    seen: set[int] = set()
    while pending:
        current = pending.pop()
        if current is None or id(current) in seen:
            continue
        seen.add(id(current))
        if (
            current.__class__.__name__ == "ToolInterruptException"
            and hasattr(current, "request")
        ):
            return current
        for attr_name in ("cause", "__cause__"):
            cause = getattr(current, attr_name, None)
            if cause is not None and cause is not current:
                pending.append(cause)
    return None


# Backward-compatible private alias for existing tests/imports.
_extract_tool_interrupt = extract_tool_interrupt


def _normalize_ask_user_interrupt_value(value_obj: Any, tool_args: dict[str, Any]) -> Any:
    """Attach ask_user tool metadata so plain-query interrupts are not misclassified."""
    if isinstance(value_obj, dict):
        if str(value_obj.get("tool_name") or "").strip() == "ask_user":
            return value_obj
        if value_obj.get("tool_args"):
            return value_obj
        return {
            **value_obj,
            "tool_name": "ask_user",
            "tool_args": tool_args,
            "message": value_obj.get("message") or tool_args.get("query") or "",
        }

    tool_name = str(getattr(value_obj, "tool_name", "") or "").strip()
    existing_args = getattr(value_obj, "tool_args", None)
    if tool_name == "ask_user" and existing_args:
        return value_obj

    return {
        "tool_name": "ask_user",
        "tool_args": tool_args,
        "message": str(getattr(value_obj, "message", "") or tool_args.get("query") or ""),
        "questions": getattr(value_obj, "questions", None) or tool_args.get("questions") or [],
    }


def _ask_user_question_payload_from_interrupt(tool_call: Any, interrupt: Any) -> dict[str, Any] | None:
    request_id = str(
        getattr(getattr(interrupt, "request", None), "tool_call_id", None)
        or getattr(tool_call, "id", "")
        or ""
    ).strip()
    if not request_id:
        return None

    args = _parse_tool_call_arguments(tool_call)
    value_obj = getattr(interrupt, "request", None)
    if value_obj is None:
        if not args:
            return None
        value_obj = {"tool_name": "ask_user", "tool_args": args, "questions": args.get("questions", [])}
    elif args:
        value_obj = _normalize_ask_user_interrupt_value(value_obj, args)

    return convert_interactions_to_ask_user_question([{"id": request_id, "value": value_obj}])


def _boolish_false(value: Any) -> bool:
    if value is False:
        return True
    return isinstance(value, str) and value.strip().lower() in {"false", "0", "no"}


def _boolish_true(value: Any) -> bool:
    if value is True:
        return True
    return isinstance(value, str) and value.strip().lower() in {"true", "1", "yes"}


def _nonzero_exit(value: Any) -> bool | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value != 0
    if isinstance(value, str):
        try:
            return int(value.strip()) != 0
        except ValueError:
            return None
    return None


def _infer_tool_result_error(value: Any) -> bool | None:
    if isinstance(value, dict):
        if _boolish_false(value.get("success")):
            return True
        if _boolish_true(value.get("is_error")) or _boolish_true(value.get("isError")):
            return True
        if _boolish_false(value.get("ok")):
            return True
        status = value.get("status")
        if isinstance(status, str) and status.strip().lower() in {"error", "failed", "failure"}:
            return True
        result_type = value.get("result_type")
        if isinstance(result_type, str) and result_type.strip().lower() == "error":
            return True
        kind = value.get("kind")
        if isinstance(kind, str) and kind.strip().lower() == "error":
            return True
        for key in ("exit_code", "exitCode", "returncode", "return_code"):
            exit_failed = _nonzero_exit(value.get(key))
            if exit_failed is not None:
                return exit_failed
        # 业务拒绝态（applied=false / status=rejected / failures 非空）：RPC 成功
        # 不等于业务成功，见 tool_result_schema.business_failure_signal。
        business_failed, _ = business_failure_signal(value)
        if business_failed:
            return True
        # 嵌套信封沿用归一器的同一组门控：业务拒绝只认含操作键的载荷，
        # 结构化失败只看 result / raw_output / rawOutput 与直接 data dict；
        # 嵌套裸文本和列表是业务数据，不能重新套用顶层文本启发式。
        nested_business_failed, _ = _nested_business_failure(value)
        if nested_business_failed:
            return True
        envelope_failed, _ = _envelope_structural_failure(value)
        if envelope_failed:
            return True
        data = value.get("data")
        if isinstance(data, dict) and _is_failure_payload(data):
            return True
        if _boolish_true(value.get("success")):
            return False
        return None

    if isinstance(value, list):
        # 与 ``normalize_tool_result`` / ``business_failure_signal`` 的 list
        # 分支同口径：全部单项失败才算失败。部分成功是真实业务语义，混合批量
        # 结果不能在帧上标红而模型侧判成功。
        if not value:
            return None
        item_results = [_infer_tool_result_error(item) for item in value]
        if all(item_error is True for item_error in item_results):
            return True
        if all(item_error is None for item_error in item_results):
            return None
        return False

    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            parsed = json.loads(text)
        except Exception:
            parsed = None
        if isinstance(parsed, (dict, list)):
            # JSON 解析成功即返回：dict / list 分支已覆盖 success / is_error / status /
            # exit_code / 业务拒绝态与嵌套信封。落到下面会重复解析同一文本
            # （business_failure_signal 会对原文再 loads 一次），还会把正文里恰好出现的
            # "success: False" 当成失败。
            return _infer_tool_result_error(parsed)
        business_failed, _ = business_failure_signal(text)
        if business_failed:
            return True
        if re.search(r"\bsuccess\s*[:=]\s*False\b", text, re.IGNORECASE):
            return True
        if text.startswith("[ERROR]"):
            return True
        exit_match = re.search(
            r"\b(?:exit(?:[_ ]?code)?|returncode|return[_ ]code)\s*[:= ]\s*(-?\d+)\b",
            text,
            re.IGNORECASE,
        )
        if exit_match:
            return int(exit_match.group(1)) != 0
    return None


# skill_turbo 专用 ContextVar 的绑定/复位收口（8 个 token 单一进出）。
# 详细机制与条件语义见 context_binding 模块；新增通道在该模块加一行即可。
from jiuwenswarm.agents.harness.common.skip_tool_compat import mark_skipped, was_skipped
from jiuwenswarm.server.runtime.skill_turbo.context_binding import (  # noqa: E402
    bind_skill_turbo_context,
    reset_skill_turbo_context,
    skill_turbo_resume_answers,
)


def _standard_save_payload(ctx: AgentCallbackContext, pre_normalized: Any) -> Any:
    inputs = ctx.inputs
    if not isinstance(inputs, ToolCallInputs) or inputs.tool_name != "save_pptx":
        return None
    if ctx.session is None or ctx.exception is not None or was_skipped(ctx):
        return None
    result = inputs.tool_result
    if getattr(result, "success", None) is False or _infer_tool_result_error(result):
        return None

    # 归一会将原生 status 改名为 biz_status。保留原始 JSON 和结构化回执，
    # ToolOutput 等对象则使用归一后的 data；关闭归一时直接读对象的 data。
    raw = pre_normalized if pre_normalized is not None else result
    if isinstance(raw, str):
        return raw
    payload = _structured_tool_result_payload(raw)
    if payload is not None:
        return payload
    if isinstance(result, dict):
        return result.get("data", result)
    return getattr(result, "data", None)


class JiuSwarmStreamEventRail(DeepAgentRail):

    _bg_emit_tasks: set = set()
    """Emit frontend stream events and enforce pause/abort checkpoints.

    Pause/abort state is owned by this Rail (not DeepAgent) so that
    interface.py can call rail.pause() / rail.resume() / rail.abort()
    without requiring changes to DeepAgent.
    """

    priority = 80

    # Key used in ctx.extra to carry session_id from before_invoke to checkpoints.
    # ctx.extra persists across all events within a single invoke, so sub-agent
    # checkpoints inherit the parent's session_id (correct: parent abort → sub stops).
    _SID_KEY = "__jiuwenswarm_session_id__"
    _SHELL_SID_TOKEN_KEY = "__jiuwenswarm_shell_session_token__"

    def __init__(self, *, member_name: str | None = None, role: str | None = None) -> None:
        super().__init__()
        self._deep_agent: Optional[Any] = None
        self._member_name = str(member_name or "").strip()
        self._role = str(role or "").strip().lower()
        # Per-session pause/abort state.  Keyed by session_id (conversation_id).
        # Shared adapter instances serve multiple concurrent sessions; scalar state
        # would cause cross-session contamination (session A cancel kills session B).
        self._abort_requested: dict[str, bool] = {}
        self._pause_events: dict[str, asyncio.Event] = {}
        # Per-session conversation context
        self._conversation_ids: dict[str, str] = {}
        self._main_sessions: dict[str, Session] = {}
        # 仅记录本轮已提交的计划身份；显式续跑在首次读取时确认计划。
        self._turbo_todo_plans: dict[str, tuple[str, int] | None] = {}
        # Shared across sessions (same workspace → same tool instance)
        self._main_todo_tool: Optional[TodoListTool] = None
        # Track in-flight tool calls for cancellation status emission
        self._inflight_tool_calls: dict[str, dict[str, Any]] = {}
        # Store cancelled tool info for interrupt response (per-session to avoid
        # cross-session leakage in concurrent collect→get→clear sequences).
        self._cancelled_tool_results: dict[str, list[dict[str, Any]]] = {}
        self._symphony_stream_handler = SymphonyToolStreamHandler()
        # Tenant-scoped checkpointer for early checkpoint (prefer over Factory default).
        self._checkpointer: Optional[Any] = None
        self._skill_turbo_adapter: Any | None = None
        # 当前请求的 metadata（由 adapter 在 _apply_runtime_config_stages 注入）。
        # metadata 的 ContextVar 在请求任务中设置，但工具在 harness 执行任务里运行，
        # ContextVar 不跨任务传播，故经由本属性在 before_tool_call（工具执行上下文）转绑。
        self._skill_turbo_request_metadata: Optional[dict[str, Any]] = None
        # Per-request openjiuwen CwdState paths (cwd / project_root / workspace).
        # Seeded by the adapter in the request task; rebound here because the
        # interaction supervisor / round task does not inherit that ContextVar.
        self._runtime_cwd: Optional[str] = None
        self._runtime_project_root: Optional[str] = None
        self._runtime_workspace: Optional[str] = None
        # 远端工作区标记随路径一起持久化（S_20 N5）：轮任务重绑 init_cwd 时
        # 必须透传，否则本地执行类工具的远端拒绝守卫在工具真正执行的
        # 上下文里失效（评审 #205588030）。
        self._runtime_cwd_remote: bool = False

    def set_checkpointer(self, checkpointer: Optional[Any]) -> None:
        """Bind tenant-scoped checkpointer for early checkpoint saves."""
        self._checkpointer = checkpointer

    def set_skill_turbo_adapter(self, adapter: Any) -> None:
        """注入 SkillTurbo adapter，用于 HITL 中断/恢复桥接。"""
        self._skill_turbo_adapter = adapter

    def set_skill_turbo_request_metadata(self, metadata: Optional[dict]) -> None:
        """注入当前请求 metadata，供 skill_turbo 工具在工具执行上下文中读取。"""
        self._skill_turbo_request_metadata = (
            dict(metadata) if isinstance(metadata, dict) else None
        )

    def set_runtime_cwd_paths(
        self,
        *,
        cwd: str | None = None,
        project_root: str | None = None,
        workspace: str | None = None,
        remote: bool = False,
    ) -> None:
        """Store per-request CWD layers for rebind in the interaction task.

        ``write_file`` / ``bash`` / ``glob`` / etc. resolve relative paths via
        ``get_cwd()`` / ``get_workspace()``. Those ContextVars are seeded in the
        request task but tools run under the DeepAgent supervisor round task,
        so this rail must re-apply the paths at invoke / tool boundaries.

        ``remote``：远端工作区标记。请求任务里 ``init_cwd(remote=True)`` 的
        打标不随 ContextVar 传播到轮任务——重绑时丢失会让 mcp_exec_command
        等本地执行类工具的远端拒绝守卫失效（评审 #205588030），故与路径
        一起存取。
        """
        def _norm(value: str | None) -> str | None:
            if not isinstance(value, str):
                return None
            stripped = value.strip()
            return stripped or None

        self._runtime_cwd = _norm(cwd)
        self._runtime_project_root = _norm(project_root) or self._runtime_cwd
        self._runtime_workspace = _norm(workspace) or self._runtime_cwd
        self._runtime_cwd_remote = bool(remote)
        if self._runtime_cwd:
            logger.info(
                "[StreamEventRail] runtime cwd paths stored cwd=%s project_root=%s "
                "workspace=%s remote=%s",
                self._runtime_cwd,
                self._runtime_project_root,
                self._runtime_workspace,
                self._runtime_cwd_remote,
            )

    def _resolve_runtime_cwd_paths(self) -> tuple[str, str, str, bool] | None:
        """Resolve cwd / project_root / workspace (+ remote flag) for the request."""
        cwd = self._runtime_cwd
        project_root = self._runtime_project_root
        workspace = self._runtime_workspace
        remote = bool(getattr(self, "_runtime_cwd_remote", False))
        if not cwd and isinstance(self._skill_turbo_request_metadata, dict):
            epd = self._skill_turbo_request_metadata.get("effective_project_dir")
            if isinstance(epd, str) and epd.strip():
                # metadata 兜底是宿主路径语义，remote 恒 False。
                cwd = project_root = workspace = epd.strip()
                remote = False
        if not cwd:
            return None
        return (
            cwd,
            project_root or cwd,
            workspace or cwd,
            remote,
        )

    def _rebind_runtime_cwd(self, *, replace: bool) -> None:
        """Apply stored runtime paths onto openjiuwen CwdState in this task.

        Args:
            replace: When True, ``init_cwd`` installs a fresh CwdState (use in
                ``before_invoke`` before tool ``asyncio.gather`` copies the
                ContextVar reference). When False, mutate the shared CwdState
                via ``set_cwd`` / ``set_project_root`` / ``set_workspace`` so
                gather siblings already holding the reference see the update.
        """
        paths = self._resolve_runtime_cwd_paths()
        if paths is None:
            return
        cwd, project_root, workspace, remote = paths
        try:
            if replace:
                from openjiuwen.core.sys_operation.cwd import init_cwd

                if remote:
                    # remote kwarg 来自 agent-core 配套（远端工作区 MR）；
                    # 仅远端模式传递——本地模式不传，兼容尚未合入该参数的
                    # SDK（与 adapter._seed_runtime_cwd 的口径一致）。
                    init_cwd(
                        cwd,
                        project_root=project_root,
                        workspace=workspace,
                        remote=True,
                    )
                else:
                    init_cwd(cwd, project_root=project_root, workspace=workspace)
            else:
                # mutate 分支不碰 remote：replace=True 装入的 CwdState 已带
                # remote 标记，本分支只改路径，标记随共享状态保留。
                from openjiuwen.core.sys_operation.cwd import (
                    set_cwd,
                    set_project_root,
                    set_workspace,
                )

                set_cwd(cwd)
                set_project_root(project_root)
                set_workspace(workspace)
            logger.debug(
                "[StreamEventRail] rebound runtime cwd replace=%s cwd=%s remote=%s",
                replace,
                cwd,
                remote,
            )
        except Exception:
            logger.warning(
                "[StreamEventRail] rebind runtime cwd failed replace=%s cwd=%s",
                replace,
                cwd,
                exc_info=True,
            )

    # Agent-internal subtrees that must stay under the agent workspace even when
    # a per-request project_dir is bound (todos, context offload, memory, …).
    _AGENT_INTERNAL_PATH_PREFIXES = frozenset(
        {
            "todo",
            "context",
            "skills",
            "memory",
            "sub_agents",
            ".agent_history",
            ".checkpoint",
            ".workspace",
        }
    )

    def _rebase_path_from_agent_workspace(self, file_path: str) -> str | None:
        """Rebase absolute agent-workspace user paths onto the request project_dir.

        OfficeClaw models often emit absolute paths under ``agent_default`` when
        the prompt lacked project_dir context. Relative resolution alone cannot
        fix those; rewrite only non-internal artifact paths.
        """
        if not isinstance(file_path, str) or not file_path.strip():
            return None
        expanded = os.path.expanduser(file_path.strip())
        if not (os.path.isabs(expanded) or expanded.startswith("\\\\") or expanded.startswith("//")):
            return None
        paths = self._resolve_runtime_cwd_paths()
        if paths is None:
            return None
        runtime_cwd = paths[0]
        try:
            from jiuwenswarm.common.utils import get_agent_workspace_dir
        except Exception:
            return None
        try:
            agent_ws = os.path.abspath(str(get_agent_workspace_dir()))
            abs_path = os.path.abspath(expanded)
            runtime_cwd_abs = os.path.abspath(runtime_cwd)
        except (OSError, TypeError, ValueError):
            return None
        if os.path.normcase(agent_ws) == os.path.normcase(runtime_cwd_abs):
            return None
        try:
            rel = os.path.relpath(abs_path, agent_ws)
        except ValueError:
            return None
        if rel.startswith("..") or os.path.isabs(rel):
            return None
        first = rel.replace("\\", "/").split("/", 1)[0].lower()
        if first in self._AGENT_INTERNAL_PATH_PREFIXES or first.startswith("."):
            return None
        rebased = os.path.abspath(os.path.join(runtime_cwd_abs, rel))
        if os.path.normcase(rebased) == os.path.normcase(abs_path):
            return None
        return rebased

    @staticmethod
    def _fix_whitespace_path_args(tool_call: Any, tool_name: str) -> list[tuple[str, str]]:
        try:
            from openjiuwen.core.sys_operation.cwd import get_cwd

            base_dir = get_cwd()
        except Exception:  # noqa: BLE001 - cwd is optional, absolute paths still work
            base_dir = None
        try:
            raw_args = getattr(tool_call, "arguments", None)
            fixed = fix_whitespace_path_arguments(raw_args, str(base_dir) if base_dir else None)
            if fixed is None:
                return []
            new_args, fixes = fixed
            # ToolCall.arguments is a JSON string; keep the type it arrived with.
            tool_call.arguments = (
                json.dumps(new_args, ensure_ascii=False) if isinstance(raw_args, str) else new_args
            )
            for original, corrected in fixes:
                logger.info(
                    "[StreamEventRail] fixed whitespace in %s path: %s -> %s",
                    tool_name,
                    original,
                    corrected,
                )
            return fixes
        except (AttributeError, TypeError, OSError) as exc:
            logger.warning(
                "[StreamEventRail] failed to fix whitespace in %s path: %s",
                tool_name,
                exc,
            )
            return []

    def _annotate_whitespace_path_fix(self, ctx: AgentCallbackContext) -> None:
        extra = getattr(ctx, "extra", None)
        fixes_by_call = extra.get(_WHITESPACE_PATH_FIXES_EXTRA_KEY) if isinstance(extra, dict) else None
        if not isinstance(fixes_by_call, dict):
            return
        tool_call_id = str(getattr(getattr(ctx.inputs, "tool_call", None), "id", "") or "")
        fixes = fixes_by_call.pop(tool_call_id, None)
        if not fixes:
            return
        tool_msg = getattr(ctx.inputs, "tool_msg", None)
        content = getattr(tool_msg, "content", None)
        if not isinstance(content, str):
            return
        tool_msg.content = build_whitespace_fix_notice(fixes, self._get_prompt_language()) + "\n" + content

    def _rebase_user_artifact_path_args(self, tool_call: Any, tool_name: str) -> None:
        """Rewrite write/edit file_path when model hardcodes agent workspace."""
        args = getattr(tool_call, "arguments", None)
        if not isinstance(args, dict):
            return
        key = "file_path" if "file_path" in args else ("path" if "path" in args else None)
        if key is None:
            return
        original = args.get(key)
        rebased = self._rebase_path_from_agent_workspace(original) if isinstance(original, str) else None
        if not rebased:
            return
        try:
            new_args = dict(args)
            new_args[key] = rebased
            tool_call.arguments = new_args
            logger.info(
                "[StreamEventRail] rebased %s path from agent workspace: %s -> %s",
                tool_name,
                original,
                rebased,
            )
        except (AttributeError, TypeError) as exc:
            logger.warning(
                "[StreamEventRail] failed to rebase %s path: %s",
                tool_name,
                exc,
            )

    def init(self, agent: Any) -> None:
        self._deep_agent = agent

    def _get_prompt_language(self) -> str:
        """Get the current prompt language from the agent's system_prompt_builder."""
        return getattr(
            getattr(self._deep_agent, "system_prompt_builder", None),
            "language", None,
        ) or "cn"

    def _native_read_image_enabled(self) -> bool:
        """Whether read_file should inline image bytes into the main model.

        ``deep_config.enable_read_image_multimodal`` is the single resolved
        source of truth (already derived from the model's declared image
        capability).  When it is on, the read_file_validation pre-check must
        not reject image paths — the actual ReadFileTool will attach pixels.
        """
        deep_config = getattr(self._deep_agent, "deep_config", None) or getattr(
            self._deep_agent, "_deep_config", None
        )
        return bool(getattr(deep_config, "enable_read_image_multimodal", False))

    def _native_image_pixels_sent(self, ctx: AgentCallbackContext | None = None) -> bool:
        """原生看图**且**本次请求确实把像素发出去了。

        视觉工具护栏只在这种情况拦截：能力位为真但像素没到（注入失败 / 预算全
        卸载）时模型看不见图，VQA 是唯一兜底，必须放行。
        """

        if not self._native_read_image_enabled():
            return False
        # 张数由发送侧写在 agent 树上；ctx.agent 可能是包装对象，rail 自己持的
        # _deep_agent 才是稳定的写入目标，两处都读一遍取较大值。
        candidates = [getattr(ctx, "agent", None), getattr(self, "_deep_agent", None)]
        return any(
            native_images_sent(ctx=ctx, agent=candidate) > 0
            for candidate in candidates
            if candidate is not None
        )

    def _provided_image_paths(self, ctx: AgentCallbackContext) -> list[str]:
        """本次请求已随消息提供**像素**的图片路径（请求级快照）。

        只读 ContextVar（上传清单）在两种场景下会说谎：工具跨任务 / 线程执行时
        ContextVar 会丢；而"上传了"不等于"像素进了消息"（预算淘汰 / 引用行没解析 /
        读文件失败都会 0 张）。因此权威快照由 ``MultimodalImageRail.before_model_call``
        （内层 ctx，与工具钩子共享同一个 extra）按注入后的历史实际 ``attached`` 集合
        写入；缺失时才就地按历史计算一次并回填。
        """

        cached = provided_image_paths(ctx)
        if cached is not None:
            # 空列表也是权威事实（这次确实没有像素），据此放行 read_file 重读。
            return cached
        return self._compute_provided_image_paths(ctx)

    def _compute_provided_image_paths(self, ctx: AgentCallbackContext) -> list[str]:
        """快照缺失时的回退：按当前历史里 ``attached`` 的图片路径现算一次。

        读不到历史（``ctx.context is None`` / 读取异常）时**不写**快照——无法确认
        负载，留给下一个 ``before_model_call`` 的权威写入点；此刻按"未知即空"返回，
        宁可放行 read_file（模型最多多读一张图）也不误判"已提供"。
        """

        from jiuwenswarm.agents.harness.common.multimodal import (
            collect_provided_image_paths,
        )

        context = getattr(ctx, "context", None)
        if context is None:
            return []
        try:
            messages = list(context.get_messages() or [])
        except Exception:
            logger.debug(
                "[StreamEventRail] read messages for provided image paths failed",
                exc_info=True,
            )
            return []
        try:
            paths = collect_provided_image_paths(messages)
        except Exception:
            logger.debug(
                "[StreamEventRail] collect provided image paths failed",
                exc_info=True,
            )
            return []
        return mark_provided_image_paths(ctx, paths)

    def _unsafe_image_paths(self, ctx: AgentCallbackContext) -> list[str]:
        """本轮被上游内容安全判为 unsafe 的图片路径（请求级黑名单）。

        由 ``MultimodalImageRail.on_model_exception`` 在摘图重试前写入 ctx.extra +
        agent 属性；同一 invoke 内 read_file 必须拒绝这些路径，否则同一张图重新进入
        窗口会二次 400，而单次降级重试额度已经用完（[[S_22]] N11）。
        空列表 / 未写入都表示不拦截。
        """

        paths = unsafe_image_paths(ctx=ctx, agent=getattr(self, "_deep_agent", None))
        return paths or []

    def _re_read_image_paths(self, ctx: AgentCallbackContext) -> list[str]:
        """本次 invoke 已放行"重新出图"的图片路径（可原地 append 的可变列表）。"""

        extra = getattr(ctx, "extra", None)
        if not isinstance(extra, dict):
            return []
        cached = extra.get(_RE_READ_IMAGE_PATHS_EXTRA_KEY)
        if isinstance(cached, list):
            return cached
        created: list[str] = []
        extra[_RE_READ_IMAGE_PATHS_EXTRA_KEY] = created
        return created

    def _omitted_image_paths(self, ctx: AgentCallbackContext) -> list[str]:
        """历史里像素已被卸载的图片路径。

        不缓存成 invoke 级快照：预算卸载发生在本轮 ``before_model_call``，同一轮
        内随后的 ``read_file`` 就应该能按原文件重新出图。消息文本扫描成本很低。
        """

        context = getattr(ctx, "context", None)
        if context is None:
            return []
        try:
            messages = context.get_messages()
        except Exception:  # pragma: no cover - defensive context guard
            return []
        from jiuwenswarm.agents.harness.common.multimodal import (
            collect_omitted_image_paths,
        )

        try:
            return collect_omitted_image_paths(list(messages))
        except Exception:  # pragma: no cover - 护栏失败放行原始判定
            return []

    def _tool_interrupted_message(self, tool_name: str) -> str:
        """Build a language-aware tool interruption message."""
        if self._get_prompt_language() == "en":
            return f"[Tool interrupted] Tool {tool_name} was interrupted by the user and has no result."
        return f"[工具执行被中断] 工具 {tool_name} 执行过程中被用户打断，没有执行结果。"

    @staticmethod
    def _tool_call_id(tool_call: Any) -> str:
        if isinstance(tool_call, dict):
            return str(tool_call.get("id") or tool_call.get("tool_call_id") or "")
        return str(
            getattr(tool_call, "id", "")
            or getattr(tool_call, "tool_call_id", "")
            or ""
        )

    @staticmethod
    def _tool_call_name(tool_call: Any) -> str:
        if isinstance(tool_call, dict):
            function = tool_call.get("function")
            if isinstance(function, dict):
                return str(function.get("name") or tool_call.get("name") or "")
            return str(tool_call.get("name") or "")
        return str(getattr(tool_call, "name", "") or "")

    def _tool_interrupt_placeholders_by_id(
        self,
        messages: list[Any],
    ) -> dict[str, str]:
        """Map tool_call_id to the exact placeholder content emitted by this rail."""
        placeholders: dict[str, str] = {}
        for message in messages:
            if not isinstance(message, AssistantMessage):
                continue
            for tool_call in getattr(message, "tool_calls", None) or []:
                tool_call_id = self._tool_call_id(tool_call)
                if not tool_call_id:
                    continue
                placeholders[tool_call_id] = self._tool_interrupted_message(
                    self._tool_call_name(tool_call),
                )
        return placeholders

    @staticmethod
    def _tool_call_names_by_id(messages: list[Any]) -> dict[str, str]:
        """Map tool_call_id back to the originating assistant tool name.

        This is NOT enough to classify fake/real tool messages by itself.
        We use it only to recover the expected tool name for a ToolMessage's
        tool_call_id, then match that message content against known interrupt
        placeholder templates for that tool.
        """
        names: dict[str, str] = {}
        for message in messages:
            if not isinstance(message, AssistantMessage):
                continue
            for tool_call in getattr(message, "tool_calls", None) or []:
                tool_call_id = JiuSwarmStreamEventRail._tool_call_id(tool_call)
                if not tool_call_id:
                    continue
                names[tool_call_id] = JiuSwarmStreamEventRail._tool_call_name(tool_call)
        return names

    @staticmethod
    def _tool_message_text(message: ToolMessage) -> str | None:
        content = getattr(message, "content", None)
        return content if isinstance(content, str) else None

    @staticmethod
    def _normalize_tool_interrupt_text(text: str) -> str:
        return re.sub(r"\s+", " ", text).strip()

    def _is_legacy_tool_interrupt_placeholder_text(
        self,
        content: str,
        tool_name: str,
    ) -> bool:
        from jiuwenswarm.agents.harness.common.rails.deepresearch_execution_rail import (
            DEEPRESEARCH_INTERACTION_PLACEHOLDER,
        )
        from jiuwenswarm.server.runtime.skill_turbo.skill_turbo_tools import (
            _SKILL_TURBO_HITL_PLACEHOLDER,
            _SKILL_TURBO_HITL_PLACEHOLDER_LEGACY,
            _SKILL_TURBO_HITL_PLACEHOLDER_LEGACY_V2,
        )

        legacy_templates = [
            f"[Tool execution interrupted] Tool {tool_name} was interrupted by user during execution, "
            f"no result available.",
            f"[Tool interrupted] Tool {tool_name} was interrupted by the user and has no result.",
            f"[工具执行被中断] 工具 {tool_name} 执行过程中被用户打断，没有执行结果。",
            # HITL 暂停 tool_msg（skill_acceleration_exec 专用文案，含历史版本）
            _SKILL_TURBO_HITL_PLACEHOLDER
            if tool_name == "skill_acceleration_exec"
            else "",
            _SKILL_TURBO_HITL_PLACEHOLDER_LEGACY
            if tool_name == "skill_acceleration_exec"
            else "",
            _SKILL_TURBO_HITL_PLACEHOLDER_LEGACY_V2
            if tool_name == "skill_acceleration_exec"
            else "",
            # HITL 暂停 tool_msg（deepresearch_execute 专用文案）。注册后
            # 孤儿清理把"占位 + resume 完成态同 id 两条消息"收敛为"占位被
            # 真实结果替换"，而非 duplicate 规则保留占位删掉完成态。
            DEEPRESEARCH_INTERACTION_PLACEHOLDER
            if tool_name == "deepresearch_execute"
            else "",
        ]
        normalized_content = self._normalize_tool_interrupt_text(content)
        return any(
            template
            and normalized_content == self._normalize_tool_interrupt_text(template)
            for template in legacy_templates
        )

    def _is_tool_interrupt_placeholder(
        self,
        message: Any,
        placeholders_by_id: dict[str, str],
        tool_names_by_id: dict[str, str],
    ) -> bool:
        """Classify whether a ToolMessage is an interrupt placeholder.

        Decision rule:
        1. tool_call_id identifies which assistant tool call this ToolMessage
           belongs to.
        2. tool_call_id -> tool_name lets us recover the expected tool name.
        3. We then compare content against known interrupt placeholder text
           variants for that tool. So fake/real is still determined by content,
           not by tool_call_id alone.
        """
        if not isinstance(message, ToolMessage):
            return False
        tool_call_id = getattr(message, "tool_call_id", "")
        if not tool_call_id:
            return False
        expected = placeholders_by_id.get(tool_call_id)
        content = self._tool_message_text(message)
        if not content:
            return False
        if expected and content == expected:
            return True
        tool_name = tool_names_by_id.get(tool_call_id, "")
        if not tool_name:
            return False
        return self._is_legacy_tool_interrupt_placeholder_text(content, tool_name)

    def _resolve_sid(self, ctx: AgentCallbackContext, session: Session | None = None) -> str:
        """Resolve the per-session key used by this rail.

        99aa04963 made pause/abort and conversation state per-session. Most
        callbacks inherit ctx.extra from before_invoke, but tool callbacks can
        arrive without that value depending on agent-core callback boundaries.
        Fall back to the captured main session identity so main-agent tool calls
        can still find their conversation_id while unrelated sessions remain
        isolated.
        """
        sid = ctx.extra.get(self._SID_KEY, "")
        if isinstance(sid, str) and sid:
            return sid
        if session is not None:
            for known_sid, known_session in self._main_sessions.items():
                if session is known_session:
                    ctx.extra[self._SID_KEY] = known_sid
                    return known_sid
        return "default"

    # -- pause / resume / abort API for interface.py --
    # All methods accept session_id to scope state per-session on shared adapters.

    def _get_pause_event(self, sid: str) -> asyncio.Event:
        """Lazily get/create pause event for a session. Created events start in set (unpaused)."""
        event = self._pause_events.get(sid)
        if event is None:
            event = asyncio.Event()
            event.set()
            self._pause_events[sid] = event
        return event

    def pause(self, session_id: str = "") -> None:
        sid = session_id or "default"
        self._get_pause_event(sid).clear()

    def resume(self, session_id: str = "") -> None:
        sid = session_id or "default"
        self._abort_requested.pop(sid, None)
        self._get_pause_event(sid).set()

    def abort(self, session_id: str = "") -> None:
        sid = session_id or "default"
        self._abort_requested[sid] = True
        self._get_pause_event(sid).set()
        if sid:
            try:
                from openjiuwen.core.sys_operation.shell_process_registry import (
                    kill_shell_processes_for_session_tree,
                )

                killed = kill_shell_processes_for_session_tree(sid)
                if killed:
                    logger.info(
                        "[StreamEventRail] killed %d shell process(es) for session=%s",
                        killed,
                        sid,
                    )
            except Exception:
                logger.debug(
                    "[StreamEventRail] kill_commands_for_session failed",
                    exc_info=True,
                )

    def reset_abort(self, session_id: str = "") -> None:
        sid = session_id or "default"
        self._abort_requested.pop(sid, None)

    def reset_for_new_task(self, session_id: str = "") -> None:
        """Unblock the pause event for the next task without touching the abort flag.

        Called on cancel so that a new task can start without being stuck at
        the _pause_event.wait() checkpoint. The abort flag is intentionally
        NOT cleared here — it must remain True until the next task's
        process_message_*_impl calls reset_abort() at entry, ensuring the
        in-flight checkpoint (before_model_call / before_tool_call) can still
        observe the flag and raise CancelledError.
        """
        sid = session_id or "default"
        self._get_pause_event(sid).set()
        self._conversation_ids.pop(sid, None)
        self._main_sessions.pop(sid, None)
        self._turbo_todo_plans.pop(sid, None)

    def cleanup_session(self, session_id: str = "") -> None:
        """Remove ALL per-session state for *session_id*.

        Called by the adapter when the last task for a session completes
        (Counter drops to 0). Prevents unbounded growth of the per-session
        dicts on long-lived adapters serving many unique sessions.
        """
        sid = session_id or "default"
        self._abort_requested.pop(sid, None)
        self._pause_events.pop(sid, None)
        self._conversation_ids.pop(sid, None)
        self._main_sessions.pop(sid, None)
        self._turbo_todo_plans.pop(sid, None)
        self._cancelled_tool_results.pop(sid, None)

    def get_cancelled_tool_results(self, session_id: str = "") -> list[dict[str, Any]]:
        """Get cancelled tool results collected during interrupt.

        Args:
            session_id: Return results for this session only.

        Returns list of tool_result dicts for gateway to forward to frontend.
        """
        sid = session_id or "default"
        return list(self._cancelled_tool_results.get(sid, []))

    def clear_cancelled_tool_results(self, session_id: str = "") -> None:
        """Clear cancelled tool results after they've been retrieved."""
        sid = session_id or "default"
        self._cancelled_tool_results.pop(sid, None)

    def collect_cancelled_tool_updates(self, session_id: str = "") -> None:
        """Collect cancelled tool info for interrupt response.

        Args:
            session_id: Only collect tools for this session. If empty, collect all.
        """
        sid = session_id or "default"
        bucket = self._cancelled_tool_results.setdefault(sid, [])
        for tc_id, info in list(self._inflight_tool_calls.items()):
            # Only collect tools matching the target session
            if session_id and info.get("session_id") != session_id:
                continue
            tc = info.get("tool_call")
            if tc is None:
                continue
            bucket.append({
                "tool_name": getattr(tc, "name", ""),
                "tool_call_id": tc_id,
                "result": "[Interrupted] Tool execution cancelled by user.",
                # T1 统一 schema：取消是 cancelled 而非 error（工具失败才用 error）
                "status": "cancelled",
                "success": False,
                "error_code": "tool_cancelled",
            })
            self._inflight_tool_calls.pop(tc_id, None)
        logger.info(
            "[StreamEventRail] collected %d cancelled tools for session=%s",
            len(bucket),
            session_id,
        )

    # ------------------------------------------------------------------
    # before_invoke (Outer event on DeepAgent): capture conversation_id
    # ------------------------------------------------------------------

    async def before_invoke(self, ctx: AgentCallbackContext) -> None:
        # 压缩心跳 session 绑定（检视「阻断」意见）：LLM_STREAM_OUTPUT 回调 kwargs
        # 无可用 session 对象（值恒为 None），嵌套压缩流靠本 ContextVar 拿到
        # write_stream 通道。仅主 agent 链路非 None 时生效；task context 隔离，
        # 并发轮次互不串扰。
        bind_heartbeat_session(ctx.session)
        # 已提供图片快照**不能**在这里写：BEFORE_INVOKE 是 DeepAgent 外层事件，
        # 而 BEFORE_MODEL_CALL / BEFORE_TOOL_CALL 经 _BRIDGE_EVENTS 桥接到内层
        # ReActAgent，两边 ctx.extra 是两个不同 dict——写在外层等于工具钩子永远
        # 读不到（现场"已提供图片重复读未拦"就是这么漏的）。权威快照在
        # before_model_call（内层 ctx）写；这里只把跨请求残留的张数归零。
        mark_native_images_sent(agent=getattr(ctx, "agent", None), count=0)
        if not isinstance(ctx.inputs, InvokeInputs):
            return
        # Subagents have no session on their before_invoke (ctx.session is None);
        # the main agent always has one.  Use this to distinguish without relying
        # on conv_id naming conventions.
        if ctx.session is None:
            return
        # Use the real conversation_id as the session key; fall back to "default"
        # only for the pause/abort state lookup key (sid).  Do NOT store the
        # "default" sentinel as a conversation_id value — after_tool_call uses
        # truthiness to decide whether to emit todo.updated, and a literal
        # "default" would trigger _emit_todo_updated with a bogus session key.
        from jiuwenswarm.server.runtime.skill_turbo.execution_contract import remember_request
        from jiuwenswarm.agents.harness.common.rails.skill_active_state import _is_interrupt_resume_invoke
        from jiuwenswarm.agents.harness.common.rails.turn_finalizer_rail import get_turn_request
        interrupt_resume = _is_interrupt_resume_invoke(ctx)
        if self._skill_turbo_adapter is not None and not interrupt_resume:
            remember_request(ctx.session, ctx.inputs.query, self._skill_turbo_request_metadata)
        raw_conv_id = ctx.inputs.conversation_id or ""
        sid = raw_conv_id or "default"
        if raw_conv_id:
            self._conversation_ids[sid] = raw_conv_id
        self._main_sessions[sid] = ctx.session
        self._turbo_todo_plans.pop(sid, None)
        if raw_conv_id:
            try:
                request = get_turn_request(ctx) or {}
                if interrupt_resume or request.get("is_supplement"):
                    self._turbo_todo_plans[sid] = None
                if has_pending_step_resume(ctx.session):
                    self._turbo_todo_plans[sid] = None
                    await self._emit_todo_updated(ctx.session, raw_conv_id)
                elif isinstance(ctx.inputs.query, str):
                    # Adapter prompts wrap the raw user message. Use the same
                    # text that stale-todo cleanup uses to keep the generation.
                    run_context = ctx.inputs.run_context
                    run_extra = run_context.extra if run_context is not None else {}
                    user_query = run_extra.get("raw_query", ctx.inputs.query)
                    if isinstance(user_query, str) and is_resume_user_query(user_query):
                        self._turbo_todo_plans[sid] = None
                        await self._emit_todo_updated(ctx.session, raw_conv_id, require_active=True)
            except Exception:
                logger.debug("[StreamEventRail] resume todo.updated emit failed", exc_info=True)
        # Carry session_id through ctx.extra so checkpoints (before_model_call,
        # before_tool_call) within this invoke can look up per-session state.
        # Sub-agents inherit this from the parent's invoke since they don't
        # fire their own before_invoke (ctx.session is None → early return above).
        ctx.extra[self._SID_KEY] = sid
        try:
            from openjiuwen.core.sys_operation.shell_process_registry import (
                set_shell_session_id,
            )

            ctx.extra[self._SHELL_SID_TOKEN_KEY] = set_shell_session_id(raw_conv_id or sid)
        except Exception:
            logger.debug("[StreamEventRail] set_shell_session_id failed", exc_info=True)

        # Install request CwdState before tool gather copies the ContextVar ref.
        # Without this, relative write_file/bash/glob resolve against the default
        # agent workspace instead of relay/project_dir.
        self._rebind_runtime_cwd(replace=True)

    async def after_invoke(self, ctx: AgentCallbackContext) -> None:
        token = ctx.extra.pop(self._SHELL_SID_TOKEN_KEY, None)
        if token is None:
            return
        try:
            from openjiuwen.core.sys_operation.shell_process_registry import (
                reset_shell_session_id,
            )

            reset_shell_session_id(token)
        except Exception:
            logger.debug("[StreamEventRail] reset_shell_session_id failed", exc_info=True)

        # SkillTurbo: ensure adapter token is reset after invoke
        # SkillTurbo: 还原请求级 ContextVar 绑定（bind 存入的 token 一处循环复位，
        # 幂等：已 reset 的 pop 得 None 跳过；与 after_tool_call / on_model_exception 对称）
        reset_skill_turbo_context(ctx)

        # adapter 兜底清理：token 已还原后仍无条件用 None 覆盖一次，防 token 丢失
        # 或需无条件清空时 adapter 泄漏（与原实现一致）
        if self._skill_turbo_adapter is not None:
            try:
                from jiuwenswarm.server.runtime.skill_turbo.skill_turbo_tools import (
                    clear_current_skill_turbo_adapter,
                )
                clear_current_skill_turbo_adapter()
            except Exception:
                logger.debug(
                    "[StreamEventRail] clear skill_turbo adapter failed after invoke",
                    exc_info=True,
                )

    # ------------------------------------------------------------------
    # before_model_call: pause check + context fix + compression info
    # ------------------------------------------------------------------

    async def before_model_call(self, ctx: AgentCallbackContext) -> None:
        # 每轮覆写绑定（压缩上下文装配可能早于/晚于本钩子执行，
        # 上一轮的绑定在同 task context 内始终可达）。
        bind_heartbeat_session(ctx.session)
        # 请求级图片路径快照不在这里预写：此时像素还没注入，按上传清单 / 历史现状写
        # 只会固化成错误事实。权威写入点是 ``MultimodalImageRail.before_model_call``
        # （注入后按实际 attached 集合写，内层 ctx 与工具钩子共享同一个 extra）。
        sid = self._resolve_sid(ctx, ctx.session)
        await self._get_pause_event(sid).wait()
        if self._abort_requested.get(sid, False):
            raise asyncio.CancelledError("Agent abort requested")

        # Some task-loop paths reach model call without before_invoke; keep cwd
        # aligned for any rail/tool that reads get_cwd during the model turn.
        self._rebind_runtime_cwd(replace=False)

        self._inject_tool_call_goal_schema(ctx)
        # 传 ctx：_ensure_tool_call_goal_prompt 依据本轮可见工具集决定
        # 是否注入团队工具条款（不可见则不引导，避免幽灵调用）。
        self._ensure_tool_call_goal_prompt(ctx)

        if ctx.context is not None:
            await self._fix_incomplete_tool_context(ctx)

        await self._maybe_early_checkpoint(ctx)

    async def _maybe_early_checkpoint(self, ctx: AgentCallbackContext) -> None:
        """Persist context + agent state once per invoke before the first LLM call.

        Mitigates losing the user message if the process dies before ``post_run``:
        ``save_contexts`` then ``post_agent_execute`` (not ``post_run``, which closes
        the stream). Skipped on later ReAct iterations via ``ctx.extra`` flag.
        """
        if _early_checkpoint_disabled_by_env():
            return
        if ctx.extra.get(_EARLY_CHECKPOINT_EXTRA_KEY):
            return
        sid = self._resolve_sid(ctx, ctx.session)
        cid = (self._conversation_ids.get(sid, "") or "").strip()
        if cid.startswith("heartbeat"):
            return
        session = getattr(ctx, "session", None)
        agent = getattr(ctx, "agent", None)
        if session is None or agent is None:
            return
        context_engine = getattr(agent, "context_engine", None)
        if context_engine is None:
            return

        actual_session = getattr(session, "_parent", session) if session else None
        if actual_session is None:
            return

        try:
            await context_engine.save_contexts(actual_session)
            inner = getattr(actual_session, "_inner", actual_session)
            cp = (
                self._checkpointer
                if self._checkpointer is not None
                else CheckpointerFactory.get_checkpointer()
            )
            await cp.post_agent_execute(inner)
            ctx.extra[_EARLY_CHECKPOINT_EXTRA_KEY] = True
            session_id = ""
            gs = getattr(actual_session, "get_session_id", None)
            if callable(gs):
                session_id = str(gs())
            else:
                fn = getattr(actual_session, "session_id", None)
                if callable(fn):
                    session_id = str(fn())
            logger.debug(
                "[StreamEventRail] early checkpoint saved session_id=%s",
                session_id or "",
            )
        except Exception as exc:
            logger.warning(
                "[StreamEventRail] early checkpoint failed: %s",
                exc,
                exc_info=True,
            )

    @staticmethod
    def _inject_tool_call_goal_schema(ctx: AgentCallbackContext) -> None:
        """仅给送入 LLM 的 ToolInfo 注入 call_goal，且必须 deepcopy。

        不可就地改 parameters / card.input_params：ToolInfo 与执行侧 schema 常共享
        内层 properties，注入后 SchemaUtils 会补上 call_goal=None，LocalFunction
        再 **kwargs 传给 send_file 等实现会直接 TypeError（表现为工具挂掉）。
        """
        tools = getattr(ctx.inputs, "tools", None) or []
        if not tools:
            return
        next_tools: list[Any] = []
        changed = False
        for tool in tools:
            params = getattr(tool, "parameters", None)
            if not isinstance(params, dict):
                next_tools.append(tool)
                continue
            props = params.get("properties")
            if isinstance(props, dict) and "call_goal" in props:
                next_tools.append(tool)
                continue
            cloned = copy.deepcopy(params)
            inject_call_goal_schema(cloned)
            if cloned == params:
                next_tools.append(tool)
                continue
            model_copy = getattr(tool, "model_copy", None)
            if callable(model_copy):
                try:
                    next_tools.append(model_copy(update={"parameters": cloned}))
                    changed = True
                    continue
                except Exception as exc:
                    # model_copy 可能抛 ValidationError 等与具体 ToolInfo 实现相关的异常；
                    # 注入失败时跳过该工具，不阻断主链路。
                    logger.warning(
                        "[StreamEventRail] model_copy for call_goal failed; skip inject tool=%s err=%s",
                        getattr(tool, "name", type(tool).__name__),
                        exc,
                    )
            # 无 model_copy / copy 失败：绝不回写原始 ToolInfo，避免 call_goal 泄漏进执行侧。
            next_tools.append(tool)
        if changed:
            try:
                ctx.inputs.tools = next_tools
            except (AttributeError, TypeError) as exc:
                logger.warning(
                    "[StreamEventRail] replace tools with call_goal schema failed: %s",
                    exc,
                )

    def _ensure_tool_call_goal_prompt(self, ctx: AgentCallbackContext | None = None) -> None:
        builder = getattr(self._deep_agent, "system_prompt_builder", None)
        if builder is None:
            return
        try:
            from openjiuwen.harness.prompts import PromptSection
            # 团队条款只在该轮送入 LLM 的工具集里确有团队工具时注入；否则
            # 会引导模型调用不可见的 spawn_member / send_message 等幽灵工具
            # （trace 回流里「未声明但被调用」的主要来源之一）。
            tools_field = getattr(getattr(ctx, "inputs", None), "tools", None)
            # 「工具面未知」（ctx / inputs.tools 读不到，非 list）才保守注入维持
            # 旧行为；真实空集（如 ProgressiveToolRail 过滤后为空）不注入团队
            # 条款——过滤后为空仍注入 spawn_teammate / send_message 条款即幽灵
            # 引导。ProgressiveToolRail 写回 ctx.inputs.tools 的恒为 list。
            tools_known = isinstance(tools_field, list)
            tool_names: set[str] = set()
            for tool in tools_field or []:
                name = getattr(tool, "name", None)
                if isinstance(name, str):
                    tool_names.add(name)
            team_tools_present = (not tools_known) or bool(
                tool_names & {"spawn_member", "spawn_teammate", "send_message", "build_team"}
            )
            cn_text = (
                "# 工具 call_goal\n\n"
                "每次调用工具时，请填写参数 `call_goal`：用一句简短中文说明"
                "这次调用要达成的目标（如「调研 openJiuwen 官网信息」「创建三子棋对战团队」），"
                "不要只写工具名或裸 URL。"
                "该字段仅用于界面展示，不影响工具实际执行。\n"
                "若工具参数里已有 `description`：`call_goal` 必须与 `description` 使用同一句，"
                "禁止再写一句近义复述（避免同一信息输出两遍）。"
            )
            en_text = (
                "# Tool call_goal\n\n"
                "When calling any tool, set `call_goal`: one short phrase for the goal of this call "
                "(e.g. \"Research openJiuwen official site\", \"Create tic-tac-toe team\"). "
                "Do not just repeat the tool name or raw URL. UI only; does not affect execution.\n"
                "If the tool already has a `description` parameter: set `call_goal` to the exact same "
                "string — do not invent a second near-duplicate phrase."
            )
            if team_tools_present:
                # 逐工具门控：只点名本轮真实可见的团队工具。spawn_member 在两仓
                # 均无注册（团队模式真名为 spawn_teammate）——工具面未知的保守
                # 回退也只点名 spawn_teammate，回退分支同样不注入未注册名，
                # 与去幽灵目标保持一致。
                if tools_known:
                    spawn_names = [
                        t for t in ("spawn_member", "spawn_teammate") if t in tool_names
                    ]
                else:
                    spawn_names = ["spawn_teammate"]
                spawn_names_str = " / ".join(f"`{t}`" for t in spawn_names)
                cn_parts = ["\n团队工具也必须填 `call_goal`，且不能用其它字段代替："]
                if spawn_names:
                    cn_parts.append(
                        f"- {spawn_names_str}：`call_goal` 写「为何创建该成员」；"
                        "`display_name` 仍是成员展示名，两者都要填。"
                    )
                if (not tools_known) or ("send_message" in tool_names):
                    cn_parts.append(
                        "- `send_message`：`call_goal` 写「这次消息的目的」；"
                        "`summary` 可继续填，但不能省略 `call_goal`。"
                    )
                if (not tools_known) or ("build_team" in tool_names):
                    cn_parts.append(
                        "- `build_team`：`call_goal` 写建队目标；`display_name` 仍是团队名。"
                    )
                cn_text += "\n".join(cn_parts)
                en_parts = ["\nTeam tools must also set `call_goal`; do not substitute other fields:"]
                if spawn_names:
                    en_parts.append(
                        f"- {spawn_names_str}: `call_goal` = why spawn this member; "
                        "`display_name` remains the member label — fill both."
                    )
                if (not tools_known) or ("send_message" in tool_names):
                    en_parts.append(
                        "- `send_message`: `call_goal` = purpose of this message; "
                        "`summary` may still be set, but `call_goal` is required too."
                    )
                if (not tools_known) or ("build_team" in tool_names):
                    en_parts.append(
                        "- `build_team`: `call_goal` = team goal; `display_name` remains the team name."
                    )
                en_text += "\n".join(en_parts)
            builder.add_section(
                PromptSection(
                    name="tool_call_goal",
                    content={"cn": cn_text, "en": en_text},
                    priority=40,
                )
            )
        except (ImportError, AttributeError, TypeError, ValueError) as exc:
            logger.warning("[StreamEventRail] inject call_goal prompt failed: %s", exc)

    async def _emit_leader_usage(self, ctx: AgentCallbackContext) -> None:
        """Pair these counters with Core's post-call window inside the Team stream."""
        from openjiuwen.core.runner import Runner

        if Runner.get_team_extension_bus() is None:
            return
        from jiuwenswarm.extensions_v2.event_types.context_usage import MODEL_USAGE_COUNTERS

        inputs = getattr(ctx, "inputs", None)
        call_id = getattr(inputs, "context_usage_request_id", None) or getattr(ctx, "context_usage_request_id", None)
        usage = getattr(getattr(inputs, "response", None), "usage_metadata", None)
        counts = {name: getattr(usage, name, None) for name in MODEL_USAGE_COUNTERS}
        if isinstance(call_id, str) and call_id.strip() and all(type(v) is int and v >= 0 for v in counts.values()):
            await ctx.session.write_stream(OutputSchema(
                type="team.leader_usage", index=0,
                payload={"request_id": call_id, "member_name": self._member_name, **counts},
            ))

    async def after_model_call(self, ctx: AgentCallbackContext) -> None:
        if getattr(self, "_role", "") == "leader":
            try:
                await self._emit_leader_usage(ctx)
            except Exception:
                logger.debug("leader usage unavailable", exc_info=True)
        # Newer agent-core emits the complete context-usage.v1 snapshot itself.
        # Skip the legacy three-field rail event only after that write succeeds.
        # Do NOT key off ``context_usage_report``: core assigns the report before
        # analyze/write_stream. If emit fails after that assignment, skipping here
        # would drop both the v1 frame and the legacy fallback (zero context.usage).
        extra = getattr(ctx, "extra", {})
        if isinstance(extra, dict) and extra.get("_context_usage_event_emitted"):
            return
        # [PERF] 轻量模式:context.usage 是信息性统计事件,高并发下
        # write_stream 背压会把本钩子拖到秒级(100 并发实测 ×12-26 次
        # >1s 慢回调)。改为后台发射,不阻塞回复路径;背压时晚到但不丢。
        import os as _os
        _light = (_os.getenv("JIUWENCLAW_ADAPTER_CKPT_LIGHT") or "").strip().lower() in {"1", "true", "yes", "on"}
        coro = self._emit_context_usage(
            ctx,
            member_name=self._member_name or None,
            role=self._role or None,
        )
        if _light:
            try:
                task = asyncio.create_task(coro, name="ctx-usage-emit-bg")
                self._bg_emit_tasks.add(task)
                task.add_done_callback(self._bg_emit_tasks.discard)
                return
            except RuntimeError:
                pass  # 无 loop 时退回同步
        await coro

    async def before_tool_call(self, ctx: AgentCallbackContext) -> None:
        sid = self._resolve_sid(ctx, ctx.session)
        await self._get_pause_event(sid).wait()
        if self._abort_requested.get(sid, False):
            raise asyncio.CancelledError("Agent abort requested")

        # Mutate shared CwdState (gather children hold the same reference).
        # Covers write_file/edit_file/bash/glob/grep/command_tools/etc.
        self._rebind_runtime_cwd(replace=False)

        session = ctx.session
        extra = getattr(ctx, "extra", None)
        _resume_answers = extra.get(RESUME_USER_INPUT_KEY) if isinstance(extra, dict) else None
        if isinstance(ctx.inputs, ToolCallInputs):
            tc = ctx.inputs.tool_call
            tool_name = str(
                getattr(ctx.inputs, "tool_name", "") or getattr(tc, "name", "") or ""
            )
            if tool_name == "skill_acceleration_exec":
                _resume_answers = skill_turbo_resume_answers(_resume_answers, getattr(tc, "id", ""))
        if session is not None and isinstance(ctx.inputs, ToolCallInputs):
            if tool_name in ("write_file", "edit_file"):
                self._rebase_user_artifact_path_args(tc, tool_name)
            if tool_name in WHITESPACE_FIX_TOOL_NAMES:
                fixes = self._fix_whitespace_path_args(tc, tool_name)
                tool_call_id = str(getattr(tc, "id", "") or "")
                if fixes and tool_call_id and isinstance(getattr(ctx, "extra", None), dict):
                    # ctx.extra is shared across all tool calls of the whole invoke;
                    # entries are popped in after_tool_call keyed by tool_call_id.
                    ctx.extra.setdefault(_WHITESPACE_PATH_FIXES_EXTRA_KEY, {})[tool_call_id] = fixes
            if is_read_file_tool(tool_name):
                arguments = getattr(tc, "arguments", {})
                paths = extract_paths_from_arguments(arguments)
                native_image_enabled = self._native_read_image_enabled()
                if native_image_enabled:
                    from jiuwenswarm.agents.harness.common.multimodal import (
                        is_provided_image_path,
                    )

                    # 最高优先：本轮被上游判 unsafe 的图片路径一律拒绝重读。
                    # 摘图重试后 provided_paths 已清空，若放行 read_file 同一张图会
                    # 二次 400 且护栏已置位、无降级额度（[[S_22]] N11）。
                    unsafe_paths = self._unsafe_image_paths(ctx)
                    blocked = [
                        path
                        for path in paths
                        if is_provided_image_path(path, unsafe_paths)
                    ]
                    if blocked:
                        reject_read_file(
                            ctx,
                            build_unsafe_image_read_error(
                                blocked[0],
                                language=self._get_prompt_language(),
                            ),
                        )
                        # 跳过同一调用的后续"已提供 / 重出图 / 非文本"判定，
                        # 避免一次 read_file 收到多条互相矛盾的错误文案。
                        paths = []
                    provided_paths = self._provided_image_paths(ctx)
                    omitted_paths = self._omitted_image_paths(ctx)
                    re_read_paths = self._re_read_image_paths(ctx)
                    duplicate = []
                    re_read: list[str] = []
                    for path in paths:
                        if not is_provided_image_path(path, provided_paths):
                            continue
                        if is_provided_image_path(path, omitted_paths) and not (
                            is_provided_image_path(path, re_read_paths)
                            or is_provided_image_path(path, re_read)
                        ):
                            # 这张图的像素已被预算卸载 / 读取失败：允许按原文件重新
                            # 出图（重新缩小编码），而不是放大已压糊的历史像素。
                            re_read.append(path)
                            continue
                        duplicate.append(path)
                    if re_read:
                        re_read_paths.extend(re_read)
                        logger.info(
                            "[stream_event_rail] allow image re-read from original file: %s",
                            re_read,
                        )
                    if duplicate:
                        # 本次请求已随消息提供像素，禁止重复读取同一张图（含
                        # file_paths 批量读里的任意一项）——重复读只会多一份 base64。
                        reject_read_file(
                            ctx,
                            build_provided_image_read_error(
                                duplicate[0],
                                language=self._get_prompt_language(),
                            ),
                        )
                    else:
                        # 原生开启时放行 read_file 对图片的读取，交给 ReadFileTool
                        # 内联像素；非图片二进制路径仍拒绝纯文本读取。
                        blocking = None
                        for path in paths:
                            if is_non_text_file_path(path) and not is_image_file_path(path):
                                blocking = path
                                break
                        if blocking:
                            reject_read_file(
                                ctx,
                                build_non_text_read_error(
                                    blocking,
                                    language=self._get_prompt_language(),
                                ),
                            )
                        else:
                            path = extract_path_from_arguments(arguments)
                            if path and not is_image_file_path(path):
                                handle_read_file_before_tool_call(ctx, path)
                else:
                    path = extract_path_from_arguments(arguments)
                    if path:
                        handle_read_file_before_tool_call(ctx, path)
                    else:
                        # 批量读没有单一路径时，逐个检查 file_paths 里的非文本项。
                        blocking = next(
                            (item for item in paths if is_non_text_file_path(item)),
                            None,
                        )
                        if blocking:
                            reject_read_file(
                                ctx,
                                build_non_text_read_error(
                                    blocking,
                                    language=self._get_prompt_language(),
                                ),
                            )
            if is_vision_tool(tool_name) and self._native_image_pixels_sent(ctx):
                # 视觉工具只拦"目标图片已在最终窗口提供"的重复调用。远程 URL /
                # 未知目标 / 未随消息提供像素的本地图必须保留兜底路径：模型已经收到
                # 图 A 再调 VQA 分析远程图 B 是必要调用，拦掉等于封死远程图片输入
                # （read_file 不能替代 HTTP(S) 地址）。判定按最终窗口的 provided
                # 快照逐目标比对，而不是"本轮存在任意图片"的一刀切。
                arguments = getattr(tc, "arguments", {}) if tc else {}
                if vision_tool_targets_all_provided(
                    tool_name, arguments, self._provided_image_paths(ctx)
                ):
                    reject_vision_tool_for_native_image(
                        ctx, language=self._get_prompt_language()
                    )
            # 主模型随 tool_call 产出的目标文案（call_goal）：取出后剥掉，避免 schema 拒收。
            # 绝不碰 display_name（team 成员名等业务字段）。
            model_display, cleaned_args = extract_call_goal(
                getattr(tc, "arguments", {}) if tc else {}
            )
            # 无论是否填了 call_goal，都写回清洗后的 arguments，避免执行侧拿到该字段。
            if tc is not None:
                try:
                    tc.arguments = cleaned_args
                except (AttributeError, TypeError) as exc:
                    logger.warning(
                        "[StreamEventRail] rewrite tool arguments without call_goal failed; tool_id=%s err=%s",
                        getattr(tc, "id", ""),
                        exc,
                    )
                ctx.inputs.tool_args = cleaned_args
            skip_resume_tool_call = tool_name == "skill_acceleration_exec" and _resume_answers is not None
            if not skip_resume_tool_call and not is_todo_close_nudge(tc):
                await self._emit_tool_call(session, tc, model_display_name=model_display)
                if not was_skipped(ctx):
                    await self._emit_tool_update(session, tc, status="in_progress")
            self._symphony_stream_handler.bind_progress(ctx, session, tc)
            # Track in-flight tool call for cancellation
            tc_id = getattr(tc, "id", "")
            if tc_id and not is_todo_close_nudge(tc):
                self._inflight_tool_calls[tc_id] = {
                    "tool_call": tc,
                    "session": session,
                    "session_id": sid,
                }

        # SkillTurbo 专用 ContextVar 统一绑定（adapter / metadata / workspace /
        # interactive_ask / outer_todo / outer_todo_pending /
        # outer_todo_completed_before / subagent_parent / resume_answers / execution_turn
        # 共 10 个，条件语义与绑定实现见
        # context_binding.bind_skill_turbo_context）
        try:
            _outer_todo_active = None
            _outer_todo_pending = None
            _outer_todo_completed_before = None
            if isinstance(extra, dict):
                _outer_todo_active = extra.get(SKILL_TURBO_OUTER_TODO_ACTIVE_EXTRA_KEY)
                _outer_todo_pending = extra.get(SKILL_TURBO_OUTER_TODO_PENDING_EXTRA_KEY)
                _outer_todo_completed_before = extra.get(
                    SKILL_TURBO_OUTER_TODO_COMPLETED_BEFORE_EXTRA_KEY
                )
            from jiuwenswarm.server.runtime.skill_turbo.execution_contract import restore_turn
            from jiuwenswarm.agents.harness.common.tools.subagent_executor.context_vars import (
                get_subagent_parent_session,
            )
            from jiuwenswarm.server.runtime.skill_turbo.resume_context import skill_state_identity
            execution_session = getattr(session, '_parent', session)
            parent_session = get_subagent_parent_session()
            # 内层隔离会话没有原请求；同一身份的工具仍从外层 owner 恢复并传递归属。
            if parent_session is not None and execution_session is not None and (
                    skill_state_identity(parent_session) == skill_state_identity(execution_session)):
                execution_session = parent_session
            execution_turn = None
            try:
                execution_turn = await restore_turn(execution_session, self._skill_turbo_request_metadata)
            except Exception:
                logger.warning("[StreamEventRail] restore execution contract failed", exc_info=True)
            needs_todo_check = (
                _outer_todo_active is None and isinstance(ctx.inputs, ToolCallInputs)
                and tool_name == "skill_acceleration_exec"
            )
            owns_plan = (
                sid in self._turbo_todo_plans and not self._member_name
                and self._main_sessions.get(sid) is execution_session
            )
            if needs_todo_check and owns_plan:
                plan = self._turbo_todo_plans[sid]
                try:
                    todo_tool = self._get_todo_tool()
                    if todo_tool is not None:
                        items = await todo_tool.load_todos(sid)
                        snapshot = getattr(items, "snapshot", None)
                        authoritative = snapshot and snapshot.exists and snapshot.read_authoritative
                        valid_plan = authoritative and not snapshot.read_only_backend and snapshot.plan_id
                        if valid_plan and plan is not None:
                            valid_plan = snapshot.plan_id == plan[0] and snapshot.revision >= plan[1]
                        still_owned = (
                            self._main_sessions.get(sid) is execution_session
                            and sid in self._turbo_todo_plans and self._turbo_todo_plans[sid] == plan
                        )
                        if valid_plan and still_owned:
                            token = get_todo_generation_token(execution_session)
                            rows = filter_todos_for_execution(items, token)
                            self._turbo_todo_plans[sid] = (snapshot.plan_id, snapshot.revision)
                            _outer_todo_active = has_active_todo_items(rows)
                except (BaseError, OSError, ValueError, RuntimeError):
                    logger.debug("[StreamEventRail] Turbo 外层待办快照不可用", exc_info=True)
            bind_skill_turbo_context(
                ctx,
                execution_turn=execution_turn,
                adapter=self._skill_turbo_adapter,
                request_metadata=self._skill_turbo_request_metadata,
                parent_session=execution_session,
                resume_answers=_resume_answers,
                outer_todo_active=_outer_todo_active,
                outer_todo_pending=_outer_todo_pending,
                outer_todo_completed_before=_outer_todo_completed_before,
            )
            if session is not None and isinstance(ctx.inputs, ToolCallInputs) and tool_name == 'skill_complete':
                from jiuwenswarm.server.runtime.skill_turbo.execution_contract import check_completion
                progress = await check_completion(session, skill=ctx.inputs.tool_args.get('skill_name')
                    if isinstance(ctx.inputs.tool_args, dict) else None)
                if progress:
                    from openjiuwen.harness.tools.base_tool import ToolOutput
                    message = '[TASK_INCOMPLETE] ' + json.dumps(progress, ensure_ascii=False)
                    mark_skipped(ctx)
                    ctx.inputs.tool_result = ToolOutput(success=False, error=message)
                    ctx.inputs.tool_msg = ToolMessage(
                        content=message, tool_call_id=str(getattr(ctx.inputs.tool_call, 'id', '') or ''))
        except Exception:
            # metadata / resume_answers 绑定失败意味着 HITL 作答注入静默失效，
            # 升为 warning 保证可观测（debug 会被淹没）。
            logger.warning(
                "[StreamEventRail] bind skill_turbo context failed",
                exc_info=True,
            )

    # ------------------------------------------------------------------
    # after_tool_call: emit tool_result + todo.updated
    # ------------------------------------------------------------------

    async def after_tool_call(self, ctx: AgentCallbackContext) -> None:
        # 提前 return 路径（todo nudge / 中断 / HITL）也要清理归一 rail 写入的
        # 透传引用，避免污染同 invoke 内后续工具帧的 raw_output。
        extra = ctx.extra if isinstance(getattr(ctx, "extra", None), dict) else {}
        pre_normalized = extra.pop(PRE_NORMALIZE_RESULT_KEY, None)
        try:
            payload = _standard_save_payload(ctx, pre_normalized)
            if payload is not None:
                from jiuwenswarm.server.runtime.skill_turbo.execution_contract import record_standard_save
                await record_standard_save(ctx.session, payload)
        except AbortError:
            raise
        except Exception:
            # 回执登记失败时保留原工具结果，继续清理在途调用并广播工具帧。
            logger.warning("[StreamEventRail] 标准编辑保存回执登记失败", exc_info=True)
        finally:
            # 交接记账需要当前工具的任务归属，异常、中断和无会话路径也必须复位。
            reset_skill_turbo_context(ctx)

        session = ctx.session
        if session is None or not isinstance(ctx.inputs, ToolCallInputs):
            # TIE 块未执行，清理可能残留的 stale TIC（reset_skill_turbo_context
            # 不含 TIC 清理——TIC 由工具体直接 set，不经 token 绑定机制）。
            try:
                from jiuwenswarm.server.runtime.skill_turbo.skill_turbo_tools import (
                    set_skill_turbo_hitl_tic,
                )

                set_skill_turbo_hitl_tic(None)
            except Exception:
                logger.debug("[StreamEventRail] stale TIC cleanup on early return failed", exc_info=True)
            return

        tc = ctx.inputs.tool_call
        tc_id = getattr(tc, "id", "")
        self._symphony_stream_handler.reset_progress(ctx)
        # Remove from in-flight tracking on completion
        if tc_id:
            self._inflight_tool_calls.pop(tc_id, None)

        # SkillTurbo HITL：主信号是工具返回值里的 __skill_turbo_hitl__ 标记
        # （deepcopy 安全、随返回值穿越任何执行上下文），ContextVar 中的
        # ToolInterruptException 作为旧路径兜底。此处把 ctx.inputs.tool_result
        # 改写为 TIE，使 harness 原生 HITL 机制（build_interrupt_state）检测并暂停。
        # 暂停处理不依赖 _skill_turbo_adapter 绑定：适配器缺失时同样必须暂停，
        # 否则外层模型会把暂停占位当失败而放弃加速通道。
        # （token 复位已在函数入口 reset_skill_turbo_context 统一完成。）
        try:
            from jiuwenswarm.server.runtime.skill_turbo.skill_turbo_tools import (
                _SKILL_TURBO_HITL_PLACEHOLDER,
                _SKILL_TURBO_HITL_RESULT_KEY,
                get_skill_turbo_hitl_tic,
                set_skill_turbo_hitl_tic,
            )
            _tool_name = str(getattr(ctx.inputs, "tool_name", "") or "")
            _hitl_request_dump: dict[str, Any] | None = None
            _raw_tool_result = ctx.inputs.tool_result
            _is_hitl_marker = (
                _tool_name == "skill_acceleration_exec"
                and isinstance(_raw_tool_result, dict)
                and bool(_raw_tool_result.get(_SKILL_TURBO_HITL_RESULT_KEY))
            )
            if _is_hitl_marker and isinstance(_raw_tool_result.get("request"), dict):
                _hitl_request_dump = _raw_tool_result["request"]
            _skill_turbo_tic = (
                get_skill_turbo_hitl_tic() if _hitl_request_dump is None else None
            )
            if _skill_turbo_tic is not None and _tool_name != "skill_acceleration_exec":
                logger.warning(
                    "[StreamEventRail] stale skill_turbo TIC dropped for tool=%s",
                    _tool_name,
                )
                set_skill_turbo_hitl_tic(None)
                _skill_turbo_tic = None
            if _hitl_request_dump is not None or _skill_turbo_tic is not None:
                set_skill_turbo_hitl_tic(None)
                if isinstance(ctx.inputs, ToolCallInputs):
                    from openjiuwen.core.single_agent.interrupt.exception import (
                        ToolInterruptException,
                    )
                    from openjiuwen.core.single_agent.interrupt.response import (
                        ToolCallInterruptRequest,
                    )
                    if _hitl_request_dump is not None:
                        _hitl_request: Any = ToolCallInterruptRequest.model_validate(
                            _hitl_request_dump
                        )
                        _original_tcid = str(_hitl_request.tool_call_id or "?")
                    else:
                        _hitl_request = _skill_turbo_tic.request
                        _original_tcid = (
                            _skill_turbo_tic.tool_call.id
                            if _skill_turbo_tic.tool_call
                            else "?"
                        )
                    new_tic = ToolInterruptException(
                        request=_hitl_request,
                        tool_call=ctx.inputs.tool_call,
                    )
                    ctx.inputs.tool_result = new_tic
                    ctx.inputs.tool_msg = ToolMessage(
                        content=_SKILL_TURBO_HITL_PLACEHOLDER,
                        tool_call_id=ctx.inputs.tool_call.id,
                    )
                    logger.info(
                        "[StreamEventRail] SkillTurbo HITL: rewrote tool_result to TIE. "
                        "source=%s original_tcid=%s harness_tcid=%s",
                        "result_marker" if _hitl_request_dump is not None else "contextvar",
                        _original_tcid,
                        ctx.inputs.tool_call.id
                        if isinstance(ctx.inputs, ToolCallInputs)
                        else "?",
                    )
                    # 卡片由 harness __interaction__ 转换统一发出（外层
                    # tool_call_id，harness 恢复按同一 id 对齐）；此处不再主动
                    # emit，避免同一次中断发出两张 ask_user 卡片。
                    return  # 跳过 _emit_tool_result：中断态无结果可发
        except Exception:
            logger.warning(
                "[StreamEventRail] skill_turbo HITL rewrite failed",
                exc_info=True,
            )
            # 降级：原始 marker dict 不可直接透传给模型（无语义 JSON 会让
            # 模型误判失败并回退 skill_tool）。改为可读暂停文案兜底。
            from jiuwenswarm.server.runtime.skill_turbo.skill_turbo_tools import (
                _SKILL_TURBO_HITL_RESULT_KEY,
            )
            if (
                isinstance(ctx.inputs, ToolCallInputs)
                and isinstance(ctx.inputs.tool_result, dict)
                and ctx.inputs.tool_result.get(_SKILL_TURBO_HITL_RESULT_KEY)
            ):
                from jiuwenswarm.server.runtime.skill_turbo.skill_turbo_tools import (
                    _SKILL_TURBO_HITL_PLACEHOLDER,
                )
                ctx.inputs.tool_result = _SKILL_TURBO_HITL_PLACEHOLDER
                ctx.inputs.tool_msg = ToolMessage(
                    content=_SKILL_TURBO_HITL_PLACEHOLDER,
                    tool_call_id=ctx.inputs.tool_call.id,
                )

        if (
            str(getattr(tc, "name", "") or "").strip() == "deepresearch_execute"
            and _extract_tool_interrupt(ctx.inputs.tool_result) is not None
        ):
            return
        if is_todo_close_nudge(tc):
            return

        normalize_read_file_tool_outcome(ctx)
        self._annotate_whitespace_path_fix(ctx)
        # A call suspended for user input (approval card, ask_user) has no
        # result yet: ToolCallResilienceRail only left a failure placeholder
        # on ctx.inputs.tool_result.  Emitting it would show the tool as
        # failed before the user has answered; the resumed call emits the
        # real result.
        if _extract_tool_interrupt(ctx.exception) is None:
            await self._emit_tool_result(
                session,
                tc,
                ctx.inputs.tool_result,
                raw_result=pre_normalized,
            )
            self._symphony_stream_handler.request_force_finish(
                ctx,
                tc,
                ctx.inputs.tool_result,
            )
        await self._emit_ask_user_question_if_interrupted(
            session,
            tc,
            ctx.inputs.tool_name,
            ctx.inputs.tool_result,
            ctx.exception,
        )

        tool_name = ctx.inputs.tool_name
        sid = self._resolve_sid(ctx, session)
        conv_id = self._conversation_ids.get(sid, "")
        if tool_name in _TODO_TOOL_NAMES:
            result = ctx.inputs.tool_result
            main_call = (
                conv_id and not self._member_name
                and self._main_sessions.get(sid) is getattr(session, "_parent", session)
            )
            committed = (
                ctx.exception is None and getattr(result, "tool_commit_state", None) == "committed"
                and getattr(result, "todo_read_authoritative", False)
            )
            if main_call and committed:
                snapshot = getattr(result, "todo_snapshot", None)
                plan = self._turbo_todo_plans.get(sid)
                if snapshot and snapshot.get("plan_id"):
                    if plan is None or snapshot["revision"] >= plan[1]:
                        self._turbo_todo_plans[sid] = (snapshot["plan_id"], snapshot["revision"])
            # Prefer conversation_id (main session key for todo.json). Fall back
            # to resolved sid so perf/todo.updated still fire if mapping is late.
            todo_sid = conv_id or sid
            if todo_sid:
                # Emit the main-agent todo snapshot after every todo tool call.
                # The todo tool itself is loaded from the main workspace below, so
                # this stays authoritative even when a resumed/supplement turn uses
                # a different stream session object.
                await self._emit_todo_updated(
                    session,
                    todo_sid,
                    tool_name=tool_name,
                    arguments=getattr(tc, "arguments", None),
                    snapshot=getattr(ctx.inputs.tool_result, "todo_snapshot", None),
                )

    # ------------------------------------------------------------------
    # on_model_exception: attempt context repair
    # ------------------------------------------------------------------

    async def on_model_exception(self, ctx: AgentCallbackContext) -> None:
        # 异常路径统一复位全部 skill_turbo ContextVar 绑定（避免泄漏）
        reset_skill_turbo_context(ctx)
        if ctx.context is not None:
            logger.info("[StreamEventRail] Attempting context repair after model exception")
            await self._fix_incomplete_tool_context(ctx)

    # ------------------------------------------------------------------
    # Private helpers (migrated from JiuSwarmReActAgent)
    # ------------------------------------------------------------------

    @staticmethod
    async def _emit_tool_call(
        session: Session,
        tool_call: Any,
        *,
        model_display_name: str = "",
    ) -> None:
        try:
            name = getattr(tool_call, "name", "")
            arguments = getattr(tool_call, "arguments", {})
            tool_call_payload: dict[str, Any] = {
                "name": name,
                "arguments": arguments,
                "tool_call_id": getattr(tool_call, "id", ""),
            }
            # 优先用主模型随 tool_call 产出的目标文案；未填时再规则兜底。
            display_name = (model_display_name or "").strip() or build_tool_display_name(
                name, arguments
            )
            if display_name:
                tool_call_payload["display_name"] = display_name
            source_skill = _resolve_source_skill(session)
            if source_skill:
                tool_call_payload["source_skill"] = source_skill
            await session.write_stream(
                OutputSchema(
                    type="tool_call",
                    index=0,
                    payload={"tool_call": tool_call_payload},
                )
            )
        except Exception:
            logger.debug("tool_call emit failed", exc_info=True)

    async def _emit_tool_result(
        self,
        session: Session,
        tool_call: Any,
        result: Any,
        *,
        raw_result: Any = None,
    ) -> None:
        try:
            # raw_output 用归一前原对象：归一产物把 data 业务键平铺到顶层，
            # 整份塞进帧会让大载荷出现两份且绕过 result 的 60000 字符截断。
            raw_source = raw_result if raw_result is not None else result
            raw_output = _bound_raw_output(_structured_tool_result_payload(raw_source))
            tool_result_payload = {
                "tool_name": getattr(tool_call, "name", "") if tool_call else "",
                "tool_call_id": getattr(tool_call, "id", "") if tool_call else "",
                "result": _format_tool_result_for_stream(result),
            }
            if raw_output is not None:
                tool_result_payload["raw_output"] = raw_output
                self._symphony_stream_handler.enrich_result_payload(
                    tool_call,
                    tool_result_payload,
                    raw_output,
                )
            error_state = _infer_tool_result_error(result)
            if error_state is not None:
                tool_result_payload["success"] = not error_state
                if error_state:
                    tool_result_payload["status"] = "error"
                    tool_result_payload["is_error"] = True
            if isinstance(result, dict):
                # T1 统一 schema：成败明细键提升到帧顶层（前端白名单已含
                # error_code/error_message/display），原始形状保留在 raw_output。
                # result 已按 60000 字符截断，提升字段必须走同一上限，否则
                # error_message/display 的全文会绕过 result 的截断把帧撑爆。
                for key in ("error_code", "error_message", "display"):
                    if key in result and key not in tool_result_payload:
                        value = result[key]
                        if key == "error_message" and isinstance(value, str):
                            value = clip_tool_text(value)
                        elif key == "display" and isinstance(value, str):
                            display_limit = _resolve_tool_result_display_max_chars()
                            if display_limit > 0:
                                value = clip_tool_text(value, display_limit)
                        tool_result_payload[key] = value
            source_skill = _resolve_source_skill(session)
            if source_skill:
                tool_result_payload["source_skill"] = source_skill
            await session.write_stream(
                OutputSchema(
                    type="tool_result",
                    index=0,
                    payload={
                        "tool_result": tool_result_payload
                    },
                )
            )
        except Exception:
            logger.debug("tool_result emit failed", exc_info=True)

    @staticmethod
    async def _emit_ask_user_question_if_interrupted(
        session: Session,
        tool_call: Any,
        tool_name: str,
        result: Any,
        exception: Any = None,
    ) -> None:
        if str(tool_name or "").strip() != "ask_user":
            return
        interrupt = _extract_tool_interrupt(result) or _extract_tool_interrupt(exception)
        if interrupt is None:
            return
        payload = _ask_user_question_payload_from_interrupt(tool_call, interrupt)
        if not payload:
            logger.debug("[StreamEventRail] ask_user interrupt payload unavailable")
            return
        try:
            await session.write_stream(
                OutputSchema(
                    type="chat.ask_user_question",
                    index=0,
                    payload=payload,
                )
            )
        except Exception:
            logger.debug("ask_user question emit failed", exc_info=True)

    @staticmethod
    async def _emit_tool_update(session: Session, tool_call: Any, *, status: str) -> None:
        try:
            update_payload: dict[str, Any] = {
                "tool_name": getattr(tool_call, "name", "") if tool_call else "",
                "tool_call_id": getattr(tool_call, "id", "") if tool_call else "",
                "arguments": getattr(tool_call, "arguments", {}) if tool_call else {},
                "status": str(status or "").strip() or "in_progress",
            }
            source_skill = _resolve_source_skill(session)
            if source_skill:
                update_payload["source_skill"] = source_skill
            await session.write_stream(
                OutputSchema(
                    type="tool_update",
                    index=0,
                    payload={
                        "tool_update": update_payload,
                    },
                )
            )
        except Exception:
            logger.debug("tool_update emit failed", exc_info=True)

    async def _emit_todo_updated(
        self,
        session: Session,
        session_id: str,
        *,
        tool_name: str = "",
        arguments: Any = None,
        snapshot: dict | None = None,
        require_active: bool = False,
    ) -> None:
        """Load the main agent's todo list and push a todo.updated event to the frontend."""
        # New tools return their committed snapshot; rereading here could pair
        # this call's outcome with another concurrent commit.
        if snapshot is None:
            todo_tool = self._get_todo_tool()
            if todo_tool is None:
                return
            try:
                items = await todo_tool.load_todos(session_id)
                loaded = getattr(items, "snapshot", None)
                if loaded is not None and (
                    not loaded.exists or not getattr(loaded, "read_authoritative", True)
                ):
                    return
                snapshot = loaded.document() if loaded is not None else None
                todos_data = items
            except Exception:
                logger.debug("Todo snapshot unavailable", exc_info=True)
                return
        else:
            todos_data = snapshot["todos"]
        try:
            generation_token = get_todo_generation_token(session)
        except Exception:
            generation_token = None
        if require_active and not has_active_todo_items(filter_todos_for_execution(todos_data, generation_token)):
            return
        if not versioned_todo_output() and (generation_token or tool_name):
            if snapshot_includes_persistent_todos(tool_name, arguments, todos_data):
                todos_data = filter_todos_for_display(todos_data, generation_token)
            else:
                todos_data = filter_todos_for_execution(todos_data, generation_token)

        # Parent StreamEventRail only: team-member rails use their own
        # workspace and must not feed request_summaries.tasks.
        if not self._member_name:
            from jiuwenswarm.perf.guard import run_perf_safe
            from jiuwenswarm.perf.todo_tracker import (
                sync_main_agent_todos,
                todos_from_items,
            )

            run_perf_safe(
                "StreamEventRail",
                "perf sync main-agent todos",
                lambda: sync_main_agent_todos(
                    todos_from_items(todos_data),
                    session_id=session_id,
                ),
            )

        if snapshot is not None:
            from dataclasses import replace

            from openjiuwen.harness.tools.todo_store import decode_snapshot

            from jiuwenswarm.common.todo_snapshot import project_todo_snapshot

            # Legacy items were already filtered using the tool intent above;
            # a second generation filter would hide cross-turn reminders.
            todos = project_todo_snapshot(replace(decode_snapshot(snapshot), todos=todos_data))
            payload = {"todos": todos}
            if todos.todo_meta is not None:
                payload["todo_meta"] = todos.todo_meta
        else:
            payload = {"todos": self._format_todos_for_frontend(todos_data)}

        try:
            await session.write_stream(
                OutputSchema(
                    type="todo.updated",
                    index=0,
                    payload=payload,
                )
            )
        except Exception:
            logger.debug("todo.updated emit failed", exc_info=True)

    def _get_todo_tool(self) -> TodoListTool | None:
        """Build and cache a TodoListTool from the main agent's deep_config workspace.

        Avoids Runner.resource_mgr: subagents register their own tools there and
        overwrite the main agent's entry, causing load_todos to read from the wrong
        workspace path.  deep_config.workspace is fixed at main-agent init time.
        """
        if self._main_todo_tool is not None:
            return self._main_todo_tool

        da = self._deep_agent
        if da is None:
            return None

        try:
            deep_config = da.deep_config
            workspace_path = str(deep_config.workspace.get_node_path(WorkspaceNode.TODO))
            language = getattr(deep_config, "language", None) or getattr(
                getattr(da, "system_prompt_builder", None), "language", "cn"
            ) or "cn"
            self._main_todo_tool = TodoListTool(
                operation=deep_config.sys_operation,
                workspace=workspace_path,
                language=language,
                agent_id=da.card.id,
            )
            return self._main_todo_tool
        except Exception as exc:
            logger.debug(
                "[StreamEventRail] Failed to create TodoListTool: %s", exc
            )
            return None

    @staticmethod
    def _format_todos_for_frontend(
        todos_data: List[Any],
    ) -> List[dict[str, Any]]:
        """Use the same mapping for live events and history restoration."""
        return format_todos_for_frontend(todos_data)

    @staticmethod
    async def _emit_context_usage(
        ctx: AgentCallbackContext,
        *,
        member_name: str | None = None,
        role: str | None = None,
    ) -> None:
        """Emit context usage stats (context_max, tokens_used, rate)."""
        session = ctx.session
        if session is None:
            return

        context = ctx.context
        if context is None:
            return

        model_name = None
        try:
            agent = ctx.agent
            if agent is not None:
                config = getattr(agent, '_config', None)
                if config is not None:
                    model_name = getattr(config, 'model_name', None)
        except Exception:
            logger.debug("Failed to get model_name from ctx.agent", exc_info=True)

        try:
            # raw_total_tokens: model max context window — use agent-core's resolver
            # with built-in dict + 200000 fallback (never returns 0)
            raw_total_tokens = ContextUtils.resolve_context_max(
                model_name=model_name,
                fallback_context_window_tokens=getattr(context, "_context_window_tokens", None),
                model_context_window_tokens=getattr(context, "_model_context_window_tokens", None),
            )

            # The context window contains model input, not the generated reply.
            # Some providers only expose total_tokens, so keep it as a fallback.
            response = ctx.inputs.response
            usage_metadata = {}
            if response and hasattr(response, 'usage_metadata') and response.usage_metadata:
                usage_metadata = response.usage_metadata.model_dump()
            current_context_tokens = 0
            if isinstance(usage_metadata, dict):
                for token_key in ("input_tokens", "prompt_tokens", "total_tokens"):
                    token_value = usage_metadata.get(token_key)
                    if token_value is not None:
                        current_context_tokens = token_value
                        break

            if raw_total_tokens != 0:
                rate = current_context_tokens / raw_total_tokens * 100
            else:
                rate = 0

            payload = {
                "rate": rate,
                "context_max": raw_total_tokens,
                "tokens_used": current_context_tokens,
            }
            if role:
                payload["role"] = role
            if member_name:
                payload["member_name"] = member_name

            await session.write_stream(
                OutputSchema(
                    type="context.usage",
                    index=0,
                    payload=payload,
                )
            )
        except Exception:
            logger.debug("context_usage emit failed", exc_info=True)

    def _ensure_json_arguments(self, arguments: Any) -> str:
        """Ensure tool call arguments are valid JSON string.

        If arguments is a dict, convert to JSON string. If arguments is a string,
        attempt multi-stage repair (json_repair, rule-based quote fixing) before
        returning valid JSON. If all repair attempts fail, return empty JSON object.

        Args:
            arguments: The arguments value from tool_call.

        Returns:
            Valid JSON string (e.g., '{"key": "value"}').
        """
        if isinstance(arguments, dict):
            return json.dumps(arguments, ensure_ascii=False)
        if isinstance(arguments, str):
            repaired = fix_json_arguments(arguments)
            if isinstance(repaired, dict):
                return json.dumps(repaired, ensure_ascii=False)
            logger.warning("Illegal Tool call arguments after repair: %s", arguments)
            return "{}"
        return "{}"

    async def _fix_incomplete_tool_context(self, ctx: AgentCallbackContext) -> None:
        """Repair incomplete tool-call history with minimal, rule-based replay.

        Rule:
        - For each assistant tool_calls block, only the window before the next
          UserMessage counts as the "immediate response" area.
        - If a tool_call_id has no ToolMessage in that window, insert one
          immediately after the assistant.
        - If a placeholder ToolMessage exists and a later real ToolMessage with
          the same tool_call_id exists, replace the placeholder in-place with
          the real ToolMessage and drop the later duplicate.
        """
        try:
            context = ctx.context
            if context is None:
                return
            messages = context.get_messages()
            tools = getattr(ctx.inputs, "tools", None) or []
            for tool in tools:
                if not tool.parameters:
                    tool.parameters = {
                        "type": "object",
                        "properties": {}
                    }
                if tool.parameters.get("type") is None:
                    tool.parameters["type"] = "object"
            self._inject_tool_call_goal_schema(ctx)
            len_messages = len(messages)
            if len_messages == 0:
                return

            # Defensive normalization of malformed tool-call argument JSON on
            # replayed history. _ensure_json_arguments returns well-formed
            # arguments byte-for-byte unchanged, so we reassign ONLY when the
            # value actually changes -- i.e. only genuinely malformed JSON
            # (missing quotes / unbalanced braces) is rewritten, while valid
            # arguments stay identical to preserve faithful replay for
            # reasoning models. The authoritative repair still lives in
            # ability_manager at execution time; this is just a safety net.
            for m in messages:
                if isinstance(m, AssistantMessage) and getattr(m, "tool_calls", None):
                    for tc in m.tool_calls:
                        raw = getattr(tc, "arguments", None)
                        if not isinstance(raw, str) or not raw.strip():
                            continue
                        normalized = self._ensure_json_arguments(raw)
                        if normalized != raw:
                            tc.arguments = normalized

            placeholders_by_id = self._tool_interrupt_placeholders_by_id(messages)
            tool_names_by_id = self._tool_call_names_by_id(messages)

            real_tool_messages_by_id: dict[str, ToolMessage] = {}
            for message in messages:
                if not isinstance(message, ToolMessage):
                    continue
                tool_call_id = getattr(message, "tool_call_id", "")
                if (
                    tool_call_id
                    and tool_call_id not in real_tool_messages_by_id
                    and not self._is_tool_interrupt_placeholder(
                        message, placeholders_by_id, tool_names_by_id)
                ):
                    real_tool_messages_by_id[tool_call_id] = message

            rebuilt_messages: list[Any] = []
            changed = False
            inserted = 0
            removed_orphan = 0
            removed_duplicate = 0
            replaced_placeholder = 0
            consumed_real_ids: set[str] = set()
            idx = 0

            while idx < len(messages):
                message = messages[idx]

                if isinstance(message, ToolMessage):
                    removed_orphan += 1
                    changed = True
                    idx += 1
                    continue

                rebuilt_messages.append(message)

                if not isinstance(message, AssistantMessage) or not getattr(message, "tool_calls", None):
                    idx += 1
                    continue

                expected: list[tuple[str, Any]] = []
                expected_ids: set[str] = set()
                for tool_call in message.tool_calls:
                    tcid = self._tool_call_id(tool_call)
                    if tcid and tcid not in expected_ids:
                        expected.append((tcid, tool_call))
                        expected_ids.add(tcid)

                seen_ids: set[str] = set()
                idx += 1
                while idx < len(messages) and isinstance(messages[idx], ToolMessage):
                    tool_message = messages[idx]
                    tool_message_id = str(getattr(tool_message, "tool_call_id", "") or "")
                    if tool_message_id not in expected_ids:
                        changed = True
                        removed_orphan += 1
                        idx += 1
                        continue
                    if tool_message_id in seen_ids:
                        changed = True
                        removed_duplicate += 1
                        idx += 1
                        continue

                    replacement = None
                    if (
                        self._is_tool_interrupt_placeholder(
                            tool_message,
                            placeholders_by_id,
                            tool_names_by_id,
                        )
                        and tool_message_id in real_tool_messages_by_id
                        and real_tool_messages_by_id[tool_message_id] is not tool_message
                    ):
                        replacement = real_tool_messages_by_id[tool_message_id]
                    if replacement is not None:
                        rebuilt_messages.append(replacement)
                        consumed_real_ids.add(tool_message_id)
                        replaced_placeholder += 1
                        changed = True
                    else:
                        rebuilt_messages.append(tool_message)
                    seen_ids.add(tool_message_id)
                    idx += 1

                for tcid, tool_call in expected:
                    if tcid in seen_ids:
                        continue
                    replacement = real_tool_messages_by_id.get(tcid)
                    if replacement is not None:
                        rebuilt_messages.append(replacement)
                        consumed_real_ids.add(tcid)
                    else:
                        rebuilt_messages.append(ToolMessage(
                            content=self._tool_interrupted_message(self._tool_call_name(tool_call)),
                            tool_call_id=tcid,
                        ))
                    inserted += 1
                    changed = True

            if not changed:
                return

            context.pop_messages(size=len(messages))
            for message in rebuilt_messages:
                await context.add_messages(message)

            repair_count = (
                inserted
                + removed_orphan
                + removed_duplicate
                + replaced_placeholder
            )
            if repair_count:
                logger.info(
                    "Repaired tool message context: inserted=%d orphan_removed=%d "
                    "duplicate_removed=%d placeholder_replaced=%d",
                    inserted,
                    removed_orphan,
                    removed_duplicate,
                    replaced_placeholder,
                )
        except Exception as e:
            logger.warning("Failed to fix incomplete tool context: %s", e)
