# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Progressive tool rail - stable base schema with deferred tool access.

- eager_tools: always visible in the model tools schema
- skill-gated tools: direct-visible only while their required skill is active
- recall_compressed_context: kept in the schema when registered, ungated, and
  not disabled, even if it is absent from eager_tools. It is not listed as a
  deferred tool, so navigation does not tell the model that a direct call fails
- deferred_tools: registered at runtime but hidden from schema; accessed via
  tools_search + invoke_tool
- disabled_tools / DisabledToolsRail: excluded from schema, navigation,
  tools_search, and invoke_tool

Fixed schema maximizes LLM prefix caching while keeping rarely used tools reachable.
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import ExitStack, contextmanager, nullcontext
from typing import Any

import anyio
from openjiuwen.core.runner import Runner
from openjiuwen.core.single_agent.ability_manager import AbilityManager
from openjiuwen.core.single_agent.rail.base import AgentCallbackContext
from openjiuwen.harness.prompts import PromptSection
from openjiuwen.harness.prompts.sections import SectionName
from openjiuwen.harness.rails.base import DeepAgentRail

from jiuwenswarm.agents.harness.common.rails.multimodal_image_state import (
    native_images_sent,
    provided_image_paths,
)
from jiuwenswarm.agents.harness.common.rails.read_file_validation import (
    build_native_image_tool_error,
    is_vision_tool,
    vision_tool_targets_all_provided,
)
from jiuwenswarm.agents.harness.common.skip_tool_compat import mark_skipped
from jiuwenswarm.agents.harness.common.tool_result_schema import (
    normalize_tool_result,
)
from jiuwenswarm.agents.harness.common.tools.invoke_tool_tool import (
    InvokeToolInput,
    InvokeToolTool,
)
from jiuwenswarm.agents.harness.common.tools.tools_search_tool import (
    ToolsSearchInput,
    ToolsSearchTool,
)
from jiuwenswarm.agents.harness.common.tools.tool_result_contract import (
    is_terminal_tool_result,
)
from jiuwenswarm.common.mcp_config import (
    OFFICE_CLAW_EXPECTED_TOOL_IDS_KWARG,
    bind_active_office_claw_mcp_tools,
    bind_office_claw_from_agent,
    get_active_office_claw_mcp_tool_ids,
    is_office_claw_tool_name_live_concurrent,
    is_request_scoped_mcp_tool_id,
    office_claw_tool_identity_value,
    resolve_active_office_claw_tool_id,
)


def _office_claw_tool_env_value(tool: Any, key: str) -> str:
    return office_claw_tool_identity_value(tool, key)


# web_flash 的 fetch 超时允许写在嵌套 action 对象里：{"fetch": {"url": ..., "timeout_seconds": N}}
# （契约来源：agents/harness/flash/tools/web_flash.py 的 normalize_web_action，嵌套字段优先、
# 顶层 shortcut 只补空缺）。AbilityManager._timeout_seconds_from_args 只读参数顶层键，嵌套
# 声明对它不可见，外层 tool-call deadline 会退回 DEFAULT_TOOL_CALL_TIMEOUT(300s)，在工具自身
# 超时之前掐断长抓取。这里把嵌套声明投影到一份浅拷贝的顶层，仅供外层 deadline 解析使用；
# 传给工具的真实 arguments 不变。键顺序与 agent-core 一致：ms > seconds > bare。
_WEB_FLASH_NESTED_TIMEOUT_ACTION = "fetch"
_OUTER_DEADLINE_TIMEOUT_KEYS = (
    "timeout_ms",
    "timeoutMs",
    "timeout_seconds",
    "timeout_sec",
    "timeout",
)


def _outer_deadline_args(tool_name: str, arguments: Any) -> Any:
    """Return the arguments the outer tool-call deadline resolver should see.

    For web_flash, a valid timeout declared inside the nested ``fetch`` object is
    projected onto the top level of a shallow copy so that agent-core's
    top-level-only resolver honours it. Any top-level timeout keys are dropped
    from that copy so a stale ``timeout_ms`` cannot shadow the nested declaration
    (agent-core reads ms keys before seconds keys). When the nested object
    declares nothing usable, the original arguments are returned unchanged and
    agent-core reads the top-level keys itself.
    """
    if not isinstance(tool_name, str) or tool_name.strip().lower() != "web_flash":
        return arguments
    if not isinstance(arguments, dict):
        return arguments
    action = arguments.get(_WEB_FLASH_NESTED_TIMEOUT_ACTION)
    if not isinstance(action, dict):
        return arguments
    for key in _OUTER_DEADLINE_TIMEOUT_KEYS:
        raw = action.get(key)
        # bool is an int subclass; ``True`` must not become 1 second.
        if isinstance(raw, bool) or not isinstance(raw, (int, float, str)):
            continue
        try:
            value = float(raw)
        except (TypeError, ValueError, OverflowError):
            continue
        if math.isfinite(value) and value > 0:
            without_timeout = {
                k: v
                for k, v in arguments.items()
                if k not in _OUTER_DEADLINE_TIMEOUT_KEYS
            }
            return {**without_timeout, key: raw}
    return arguments


logger = logging.getLogger(__name__)

_LOG_PREFIX = "[ProgressiveToolRail]"
_REQUIRED_SKILL_KEY = "required_skill"
# Registered by agent-core only while compression recall is enabled. Pinning the
# name here does not register the tool; an input list without it is unchanged.
_PINNED_SCHEMA_TOOL_NAME = "recall_compressed_context"
_EAGER_DEEPRESEARCH_BINDINGS_KEY = "__eager_deepresearch_bindings__"
_DEEPRESEARCH_DIRECT_CONTEXT_TOOLS = frozenset({
    "deepresearch_execute",
    "deepresearch_stream",
    "deepresearch_register_report",
})
_DEEPRESEARCH_CONTEXT_TOOLS = _DEEPRESEARCH_DIRECT_CONTEXT_TOOLS | {
    "deepresearch_prepare_rewrite",
    "deepresearch_commit_rewrite",
    "deepresearch_generate_rewrite_html",
}
_OFFICE_CLAW_SCHEDULE_THREAD_PIN_TOOLS = frozenset(
    {
        "office_claw_register_scheduled_task",
        "office_claw_preview_scheduled_task",
        "office_claw_update_scheduled_task",
    }
)
# Terminal tool-failure loop guard (issue #6368). A tool that keeps returning
# the same error for the same arguments carries no new information; waiting for
# the model to notice wastes iterations and tokens. The counter lives in
# ctx.extra, so it is scoped to one invocation and cleared by before_invoke.
_FAILURE_LOOP_EXTRA_KEY = "__progressive_tool_failure_loop__"
_FAILURE_LOOP_TRIPPED_KEY = "__progressive_tool_failure_loop_tripped__"
_DEFAULT_FAILURE_LOOP_THRESHOLD = 3
_FAILURE_LOOP_ERROR_MAX_CHARS = 300
# Terminal-result repeat guard. An already-satisfied tool (for example a
# deduplicated send_file_to_user) keeps returning the same terminal result,
# which is a *success*, so the failure-loop guard above cannot see it. Repeating
# it yields no new information and used to burn iterations until the model was
# stopped or the process died, leaving the turn without a terminal frame.
_TERMINAL_LOOP_EXTRA_KEY = "__progressive_tool_terminal_loop__"
_TERMINAL_LOOP_TRIPPED_KEY = "__progressive_tool_terminal_loop_tripped__"
_DEFAULT_TERMINAL_LOOP_THRESHOLD = 2


def _try_parse_json_dict(value: Any) -> dict | None:
    """Parse a JSON-object string; return None for anything else."""
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text.startswith("{"):
        return None
    try:
        parsed = json.loads(text)
    except (TypeError, ValueError):
        return None
    return parsed if isinstance(parsed, dict) else None


# 重试标记键：仅顶层 requestId 是幂等重试标记——同一操作重试时会重新生成，
# 纳入计数指纹会让同形态重试永远换键。嵌套字段（如 target.clientRef）可能是
# 操作对象身份，剔除会把"不同对象的同错误失败"折叠成同一次调用，故不递归。
_VOLATILE_ARGUMENT_KEYS = frozenset({"requestId"})


def _strip_volatile_argument_keys(arguments: Any) -> Any:
    """只在顶层去掉重试标记键，嵌套结构原样保留。"""
    if not isinstance(arguments, dict):
        return arguments
    return {
        key: value
        for key, value in arguments.items()
        if key not in _VOLATILE_ARGUMENT_KEYS
    }


def _react_iteration_of(ctx: Any) -> Any:
    """Current ReAct iteration, preferring the framework field.

    The framework exposes it as ``ctx.inputs.react_iteration``. Older callers
    injected ``ctx.extra["_react_iteration"]``; keep that as a fallback only.
    """
    inputs = getattr(ctx, "inputs", None)
    iteration = getattr(inputs, "react_iteration", None)
    if iteration is not None:
        return iteration
    extra = getattr(ctx, "extra", None)
    if isinstance(extra, dict):
        return extra.get("_react_iteration")
    return None


def _payload_error_text(payload: Any) -> str:
    """Best-effort human-readable error text from a tool payload."""
    if isinstance(payload, BaseException):
        return str(payload).strip()
    if isinstance(payload, dict):
        error = payload.get("error")
        if isinstance(error, dict):
            for key in ("message", "msg", "code", "error_message"):
                value = error.get(key)
                if isinstance(value, str) and value.strip():
                    return value.strip()
        if isinstance(error, str) and error.strip() and error.strip().lower() != "none":
            return error.strip()
        for key in ("error_message", "error_msg", "errMessage", "message", "content"):
            value = payload.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
    if isinstance(payload, str):
        return payload.strip()
    return ""


def _unwrap_tool_failure(value: Any) -> tuple[bool, str]:
    """Return (failed, error_text) for a tool result, unwrapping MCP envelopes.

    ``RequestScopedOfficeClawMcpTool`` returns ``{"result": "<json text>"}``,
    so a tool-level error sits one or more envelopes below the dict that this
    rail used to stamp as ``success: True``. The shared normalizer owns the
    whole verdict, including envelope structural failures and business
    rejections under the operation-key gate, so model-facing failure and
    ``tool_stats`` / ``chat.tool_result`` stay on one predicate.
    """
    if value is None:
        return False, ""
    if isinstance(value, BaseException):
        return True, str(value).strip()
    normalized = normalize_tool_result(value)
    if normalized.get("status") != "success":
        text = (
            _payload_error_text(value)
            or normalized.get("error_message")
            or normalized.get("error")
            or ""
        )
        return True, str(text).strip()
    return False, ""


def _read_failure_loop_config() -> tuple[bool, int]:
    """Read ``execution_guard.tool_failure_loop`` with fail-open defaults."""
    try:
        from jiuwenswarm.common.config import get_config

        guard = (get_config() or {}).get("execution_guard") or {}
        policy = guard.get("tool_failure_loop") if isinstance(guard, Mapping) else None
        if not isinstance(policy, Mapping):
            policy = {}
        enabled = policy.get("enabled", True) is not False
        try:
            threshold = int(policy.get("threshold", _DEFAULT_FAILURE_LOOP_THRESHOLD))
        except (TypeError, ValueError):
            logger.warning(
                "%s invalid tool_failure_loop.threshold=%r; using default %s",
                _LOG_PREFIX,
                policy.get("threshold"),
                _DEFAULT_FAILURE_LOOP_THRESHOLD,
            )
            threshold = _DEFAULT_FAILURE_LOOP_THRESHOLD
        if threshold < 2:
            logger.warning(
                "%s tool_failure_loop.threshold=%s is below 2; using default %s",
                _LOG_PREFIX,
                threshold,
                _DEFAULT_FAILURE_LOOP_THRESHOLD,
            )
            threshold = _DEFAULT_FAILURE_LOOP_THRESHOLD
        return enabled, threshold
    except Exception:
        logger.warning(
            "%s tool_failure_loop config unreadable; using defaults",
            _LOG_PREFIX,
            exc_info=True,
        )
        return True, _DEFAULT_FAILURE_LOOP_THRESHOLD


def _read_terminal_loop_config() -> tuple[bool, int]:
    """Read ``execution_guard.terminal_result_loop`` with fail-open defaults."""
    try:
        from jiuwenswarm.common.config import get_config

        guard = (get_config() or {}).get("execution_guard") or {}
        policy = guard.get("terminal_result_loop") if isinstance(guard, Mapping) else None
        if not isinstance(policy, Mapping):
            policy = {}
        enabled = policy.get("enabled", True) is not False
        try:
            threshold = int(policy.get("threshold", _DEFAULT_TERMINAL_LOOP_THRESHOLD))
        except (TypeError, ValueError):
            logger.warning(
                "%s invalid terminal_result_loop.threshold=%r; using default %s",
                _LOG_PREFIX,
                policy.get("threshold"),
                _DEFAULT_TERMINAL_LOOP_THRESHOLD,
            )
            threshold = _DEFAULT_TERMINAL_LOOP_THRESHOLD
        if threshold < 2:
            logger.warning(
                "%s terminal_result_loop.threshold=%s is below 2; using default %s",
                _LOG_PREFIX,
                threshold,
                _DEFAULT_TERMINAL_LOOP_THRESHOLD,
            )
            threshold = _DEFAULT_TERMINAL_LOOP_THRESHOLD
        return enabled, threshold
    except Exception:
        logger.warning(
            "%s terminal_result_loop config unreadable; using defaults",
            _LOG_PREFIX,
            exc_info=True,
        )
        return True, _DEFAULT_TERMINAL_LOOP_THRESHOLD

# BUG20261117410859 注册即可见 floor 默认名单。
# pptx-mcp 套件（生产 93 工具 request-scoped 注册实测名单）由通道在 PPT 会话
# 按需挂载，却不在运维窄版 eager_tools 里：glm/deepseek 白名单模型下整组被裁，
# 模型意图（继续建页/交付）与 schema 脱节，退化为 todo 空转直到 agent_ras
# 熔断 OA.05000060。这些工具只在已注册（会话真的处于 PPT 语境）时才存在，
# floor 对非 PPT 会话零影响。交付/委派/计划模式三组是窄版 eager 列表的
# 已知缺口（send_file_to_user 缺失曾阻塞交付；plan 两件套见 BUG20261105402443）。
# 主 / subagent / team 三个装配 profile 共用同一份名单（S_08）。
DEFAULT_PROGRESSIVE_PROTECTED_EAGER_TOOLS: tuple[str, ...] = (
    # —— pptx-mcp 套件 ——
    "open_pptx",
    "switch_file",
    "ping",
    "get_deck_outline",
    "read_slide",
    "suggest_font_size",
    "render_slide",
    "snapshot_slide",
    "check_layout",
    "execute_slide_script",
    "get_native_capabilities",
    "check_native_contract",
    "read_template_structure",
    "create_template_family",
    "install_template",
    "register_media",
    "register_asset",
    "describe_ops",
    "apply_ops",
    "prepare_slide_shell",
    "compose_deck",
    "batch_add_label",
    "replace_text",
    "batch_replace_text",
    "replace_text_with_reflow",
    "find_replace_display_text",
    "organize_deck_sections",
    "apply_semantic_theme",
    "normalize_title_style",
    "light_cleanup_slides",
    "reflow_cards",
    "refresh_executive_style",
    "append_slide",
    "compose_slide",
    "duplicate_slide",
    "move_slide",
    "delete_slide",
    "add_chart_to_slide",
    "add_table_to_slide",
    "begin_ai_run",
    "commit_ai_run",
    "list_ai_snapshots",
    "restore_ai_snapshot",
    "cancel_ai_run",
    "undo",
    "redo",
    "save_pptx",
    "insert_web_image",
    "replace_image",
    # —— 交付 / 委派 / 计划模式 ——
    "send_file_to_user",
    "task_tool",
    "enter_plan_mode",
    "exit_plan_mode",
)


def resolve_protected_eager_tools(lazy_cfg: Any) -> list[str]:
    """Resolve ``tool_lazy_load.protected_eager_tools`` with the shared semantics.

    Absent key / ``None`` / malformed value → code default list (existing ops
    configs gain the floor without edits); explicit ``[]`` disables the floor.
    Returns an order-preserving deduplicated list. Shared by the main / subagent
    build (``agent_adapter/deep/progressive_tools.py``) and the team-member
    build (``agents/swarm/providers/team_progressive.py``).
    """
    value = lazy_cfg.get("protected_eager_tools") if isinstance(lazy_cfg, Mapping) else None
    if value is None:
        names = list(DEFAULT_PROGRESSIVE_PROTECTED_EAGER_TOOLS)
    elif isinstance(value, str):
        names = [item.strip() for item in value.split(",") if item.strip()]
    elif isinstance(value, list):
        names = [str(item).strip() for item in value if str(item).strip()]
    else:
        names = list(DEFAULT_PROGRESSIVE_PROTECTED_EAGER_TOOLS)
    return list(dict.fromkeys(names))


def _is_pinned_schema_tool(tool_name: str, registered_card: Any) -> bool:
    """True when the recall tool is registered and therefore directly callable."""
    return tool_name == _PINNED_SCHEMA_TOOL_NAME and registered_card is not None


def _json_safe_value(value: Any) -> Any:
    """Convert tool invoke results (e.g. ToolOutput) to JSON-serializable values."""
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, dict):
        return {k: _json_safe_value(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe_value(v) for v in value]
    model_dump = getattr(value, "model_dump", None)
    if callable(model_dump):
        try:
            return _json_safe_value(model_dump(mode="json"))
        except TypeError:
            return _json_safe_value(model_dump())
    return str(value)


def _required_skill_requirement(tool: Any) -> tuple[bool, str | None]:
    """Return whether a ToolCard declares a gate and its valid skill name.

    A missing property preserves the existing eager/deferred behavior. Once the
    property is present, malformed values remain declared but resolve to
    ``None`` so every visibility and execution surface fails closed.
    """
    properties = getattr(tool, "properties", None)
    if not isinstance(properties, Mapping) or _REQUIRED_SKILL_KEY not in properties:
        return False, None
    value = properties.get(_REQUIRED_SKILL_KEY)
    if not isinstance(value, str):
        return True, None
    skill_name = value.strip()
    if not skill_name or skill_name in {".", ".."}:
        return True, None
    if "/" in skill_name or "\\" in skill_name:
        return True, None
    return True, skill_name


def _hoist_mcp_app_block(safe_result: Any, payload: dict[str, Any]) -> None:
    """MCP Apps：内层工具结果携带的 mcp_app 块**移动**到 InvokeTool 帧顶层。

    ProgressiveToolRail 的 InvokeTool 间接调用（dev-stable 独有路径）把
    工具结果嵌在 result 一层，而前端契约读 raw_output.mcp_app 顶层键
    （develop 直调路径无此嵌套）。移动语义（pop-then-set）：嵌套层不再
    保留副本——能力提取会把整个 payload 序列化进模型上下文，复制语义
    会让模型可见面出现两份（评审 CR-10997-03）。
    """
    if isinstance(safe_result, dict) and isinstance(safe_result.get("mcp_app"), dict):
        payload["mcp_app"] = safe_result.pop("mcp_app")


class ProgressiveToolRail(DeepAgentRail):
    """Progressive tool visibility with a stable base eager-tools schema.

    - eager_tools: always visible in the model tools schema
    - protected_eager_tools: eager floor (BUG20261117410859). Request-scoped MCP
      suites (pptx-mcp) and delivery/delegation tools are registered by the
      channel exactly when the session needs them; hiding them for whitelisted
      models decouples model intent from the schema and degrades into
      no-progress loops until the agent_ras breaker fires (OA.05000060).
      Floor-ranked names stay schema-visible whenever registered, overriding
      the eager intersection. Declared (required_skill) tools are NOT floor-
      ranked: they follow the skill gate so "schema-visible" stays equivalent
      to "directly callable". DisabledToolsRail blacklist still wins
    - skill-gated tools: direct-visible only while their declared skill is active
    - recall_compressed_context: schema-visible when registered and ungated,
      ordered after eager, floor-ranked and active skill-gated tools. Disabled
      and skill gates still win. Absent from the input list, it is not invented
    - deferred_tools: registered in ability_manager but hidden from schema;
      accessed via tools_search (get schema) + invoke_tool (proxy call)
    - ordinary tool schema stays stable, maximizing LLM prefix cache
    """

    priority = 80
    # Class-level fallbacks so bare instances (object.__new__ in tests) do not
    # raise when the failure-loop policy is read before __init__ ran.
    language: str = "cn"
    _failure_loop_enabled: bool | None = None
    _failure_loop_threshold: int = _DEFAULT_FAILURE_LOOP_THRESHOLD
    _terminal_loop_enabled: bool | None = None
    _terminal_loop_threshold: int = _DEFAULT_TERMINAL_LOOP_THRESHOLD
    # Do NOT inherit this rail into a general-purpose subagent. init() /
    # before_invoke bind ``_deep_agent`` / ``_runtime_agent`` and refresh the
    # deferred-tool cache from that agent's ability_manager. Factory injects
    # parent rails by reference; the child's init then rebinds the shared
    # instance and overwrites the cache with the child's smaller tool set.
    # Parent tools_search / invoke_tool for deferred names such as
    # subagent_wait then miss (「工具 ... 未注册」) while the
    # child is still running. react.tool_lazy_load.subagents.enabled is
    # already false — this flag makes factory honor that.
    inherit_to_subagents = False

    # 裸实例兜底：仓内既有 UT 以 object.__new__ 绕过 __init__ 构造 rail、只补
    # 必要属性；类级默认保证 floor 读取点（invoke 代理、before_model_call
    # 排序、prompt_tool_allowlist）不因缺属性抛 AttributeError。正常实例由
    # __init__ 以实例属性覆盖。
    _protected_eager_tools: frozenset[str] = frozenset()
    _protected_eager_tools_order: tuple[str, ...] = ()

    def __init__(
        self,
        *,
        enabled: bool = True,
        eager_tools: list[str] | None = None,
        language: str = "cn",
        agent_id: str | None = None,
        agent_card_id: str | None = None,
        enable_for_models: list[str] | None = None,
        protected_eager_tools: list[str] | None = None,
        deepresearch_context_provider: Callable[[], dict[str, Any]] | None = None,
        active_skill_provider: Callable[[], str | None] | None = None,
        disabled_tools: list[str] | None = None,
    ) -> None:
        super().__init__()
        self.enabled = bool(enabled)
        self.eager_tools = list(eager_tools or [])
        self.language = language or "cn"
        self.agent_id = agent_id
        self.agent_card_id = str(agent_card_id or "").strip() or None
        self._enable_for_models = [
            str(item).strip().lower()
            for item in (enable_for_models or [])
            if str(item).strip()
        ]
        # 注册即可见 floor（BUG20261117410859）：名单内工具只要注册就保留在
        # schema 中，优先于懒加载裁剪（eager 交集）。declared（required_skill）
        # 名单名不适用 floor，保持既有技能门控（激活才可见可调用）。保序去重，
        # 供 before_model_call 拼接 canonical 排序 key（_order_tools_by_name_list
        # 只输出 key 内的名字，漏 key 会被静默丢弃）。
        # 名单按裸工具名匹配（CR-4 权衡记录）：与 eager_tools 同一语义——同为
        # 管理员配置的信任边界，不做套件前缀限定。ping/undo 等高通用名理论上
        # 存在跨套件同名命中，该风险对 eager_tools 同样存在；默认名单已人工
        # 核对无歧义名，若后续出现真实冲突套件再按套件前缀收紧。
        self._protected_eager_tools_order = list(
            dict.fromkeys(
                str(name).strip()
                for name in (protected_eager_tools or [])
                if str(name).strip()
            )
        )
        self._protected_eager_tools = frozenset(self._protected_eager_tools_order)
        self._cached_model_name = ""
        self._bypass_logged_model: str | None = None
        self._deepresearch_context_provider = deepresearch_context_provider
        self._active_skill_provider = active_skill_provider
        self._disabled_tools: set[str] = {
            str(name).strip()
            for name in (disabled_tools or [])
            if str(name).strip()
        }

        if "tools_search" not in self.eager_tools:
            self.eager_tools.insert(0, "tools_search")
        if "invoke_tool" not in self.eager_tools:
            self.eager_tools.insert(1, "invoke_tool")

        self._deep_agent: Any = None
        self._runtime_agent: Any = None
        self._config_agent: Any = None
        self._meta_tools: list[Any] | None = None
        self._meta_active = False
        self._owned_tool_ids: set[str] = set()
        self._cached_all_tool_infos: list[Any] = []
        self._cached_deferred_tool_infos: list[Any] = []
        # CR-13 allowlist 再同步：装配期缓存空窗返回未过滤名单，缓存填充后
        # 经 listener 回调补同步；变更检测基线见 _notify_prompt_allowlist_listeners。
        self._prompt_allowlist_listeners: list = []
        self._last_prompt_allowlist: list[str] | None = None
        # Fingerprint of deferred tool *names* last written into TOOL_NAVIGATION.
        # Instance id churn (OfficeClaw request-scoped MCP rebind) must refresh
        # invoke caches but must not rewrite this system prompt section.
        self._navigation_name_fingerprint: frozenset[str] | None = None
        # Request-scoped OfficeClaw MCP allowlist for this session agent.
        # Interaction rounds do not inherit the facade ContextVar, so
        # invoke_tool re-binds from this attribute before tool execution.
        self._office_claw_active_tool_ids: frozenset[str] | None = None
        self._office_claw_delivery_thread_id: str | None = None
        self._office_claw_invocation_id: str | None = None
        # None = resolve execution_guard.tool_failure_loop lazily on first use.
        self._failure_loop_enabled: bool | None = None
        self._failure_loop_threshold: int = _DEFAULT_FAILURE_LOOP_THRESHOLD
        # None = resolve execution_guard.terminal_result_loop lazily on first use.
        self._terminal_loop_enabled: bool | None = None
        self._terminal_loop_threshold: int = _DEFAULT_TERMINAL_LOOP_THRESHOLD
        # 计数不能放 ctx.extra：agent-core 新版本每个工具调用都新建
        # AgentCallbackContext（extra 为 per-call 副本，见 B_14），跨迭代写入丢失。
        # 终态结果快停必须跨 ReAct 迭代累计，因此按会话挂在 rail 实例上，
        # 由 before_invoke 按会话轮次清空。
        self._terminal_loop_counts: dict[tuple[str, str], tuple[int, Any]] = {}
        self._terminal_loop_tripped: set[tuple[str, str]] = set()

    def update_disabled_tools(self, disabled_tools: list[str] | None) -> None:
        """Replace the local blacklist mirror and drop stale deferred cache.

        Also clears the navigation name fingerprint (via
        ``invalidate_deferred_tool_cache``) so blacklist-driven name changes
        force a TOOL_NAVIGATION rebuild on the next model call.
        """
        self._disabled_tools = {
            str(name).strip()
            for name in (disabled_tools or [])
            if str(name).strip()
        }
        self.invalidate_deferred_tool_cache()

    def prompt_tool_allowlist(self) -> list[str]:
        """Stable schema-visible names for the prompt ``# 可用工具`` section.

        eager + floor-ranked (BUG20261117410859) in schema order. ContextAssembleRail's
        ``tool_name_allowlist`` must cover the same stable set as the tools schema —
        eager-only would describe fewer tools than the model can actually call.
        Skill-gated / pinned names stay out: they are conditional by design.
        Registered cards declaring ``required_skill`` are dropped as well (the
        schema gates them identically), so the prompt never advertises a tool
        the model cannot call. Timing (CR-13): BOTH first assembly and
        hot-reload sync run before tool cards register (empty
        ``_cached_all_tool_infos``), so the declared filter cannot apply yet
        and the unfiltered list is returned at those moments. Adapters must
        register an allowlist listener (``add_prompt_allowlist_listener``) so
        the saved allowlist is re-synced once the cache fills; without that
        re-sync the stale unfiltered list persists in ContextAssembleRail.
        """
        allowlist = [*self.eager_tools, *self._protected_eager_tools_order]
        # declared（required_skill）名单名不走 floor，eager 同理被技能门控：
        # 从 prompt 宣传面剔除，保持 宣传面 == schema 可见面 == 可直接调用面
        # （BUG20261117410859 / CR-11）。装配/热更时缓存空窗（卡片未注册）
        # 则不过滤，由 allowlist listener 在缓存填充后补同步（CR-13）。
        # 名单项大小写 ≠ 注册名时输出对齐注册卡片规范名（CR-16）；eager 与
        # floor 名单重叠经对齐后可能产生重复，去重保持宣传面单次出现。
        canonical: dict[str, str] = {}
        declared: set[str] = set()
        for card in getattr(self, "_cached_all_tool_infos", ()):
            name = str(getattr(card, "name", "") or "").strip()
            if not name:
                continue
            canonical.setdefault(name.lower(), name)
            if _required_skill_requirement(card)[0]:
                declared.add(name)
        resolved = (canonical.get(name.lower(), name) for name in allowlist)
        return [name for name in dict.fromkeys(resolved) if name not in declared]

    def add_prompt_allowlist_listener(self, callback) -> None:
        """Register a zero-arg callback fired when the prompt allowlist changes.

        CR-13：首次装配与热更同步先于卡片注册发生（缓存空窗），declared 过滤
        彼时无从判定，ContextAssemble 保存的是未过滤名单；缓存填充后无既有
        再同步点，过期名单会长期驻留。适配器经本接口登记回调，rail 在缓存
        刷新后检测到 allowlist 变化时触发，补一次同步。回调实现须自取当前
        rail/assemble 实例（重建后引用会变）。
        """
        listeners = getattr(self, "_prompt_allowlist_listeners", None)
        if listeners is None:
            listeners = []
            self._prompt_allowlist_listeners = listeners
        listeners.append(callback)

    def _notify_prompt_allowlist_listeners(self) -> None:
        listeners = getattr(self, "_prompt_allowlist_listeners", None)
        if not listeners:
            return
        try:
            allowlist = self.prompt_tool_allowlist()
        except Exception as exc:
            logger.warning(
                "%s prompt allowlist recompute failed: %s", _LOG_PREFIX, exc
            )
            return
        if allowlist == getattr(self, "_last_prompt_allowlist", None):
            return
        self._last_prompt_allowlist = list(allowlist)
        for callback in list(listeners):
            try:
                callback()
            except Exception as exc:
                logger.warning(
                    "%s prompt allowlist listener failed: %s", _LOG_PREFIX, exc
                )

    def _current_disabled_tools(self) -> frozenset[str]:
        """Union of constructor seed and live DisabledToolsRail when reachable.

        Progressive filters deferred tools using the constructor/hot-reload seed
        first. When ``_runtime_agent`` / ``_deep_agent`` still points at a
        DeepAgent with ``find_rails_by_type``, also merge the live
        ``DisabledToolsRail`` blacklist. Bridge callbacks may leave only the
        seed effective; enterprise blacklists rely on that seed at rail build.
        """
        names = set(getattr(self, "_disabled_tools", None) or ())
        # Tests often build rails via object.__new__ without __init__; tolerate
        # missing attrs so invoke_tool paths stay fail-closed rather than crash.
        agent = getattr(self, "_runtime_agent", None) or getattr(
            self, "_deep_agent", None
        )
        find = getattr(agent, "find_rails_by_type", None) if agent is not None else None
        if not callable(find):
            return frozenset(names)
        try:
            from jiuwenswarm.agents.harness.common.rails.disabled_tools_rail import (
                DisabledToolsRail,
            )
        except ImportError:
            return frozenset(names)
        try:
            for rail in find((DisabledToolsRail,)) or ():
                names.update(getattr(rail, "_disabled_tools", ()) or ())
        except Exception as exc:
            logger.debug(
                "%s failed to read DisabledToolsRail blacklist: %s",
                _LOG_PREFIX,
                exc,
            )
        return frozenset(name for name in names if name)

    def _current_active_skill(self) -> str | None:
        """Read the session's active skill without trusting provider failures."""
        provider = getattr(self, "_active_skill_provider", None)
        if provider is None:
            return None
        try:
            value = provider()
        except Exception as exc:  # noqa: BLE001 - provider failure must fail closed
            logger.warning("%s failed to read active skill: %s", _LOG_PREFIX, exc)
            return None
        if not isinstance(value, str):
            return None
        return value or None

    @staticmethod
    def _tool_by_name(tools: Iterable[Any], tool_name: str) -> Any | None:
        for tool in tools:
            if str(getattr(tool, "name", "") or "") == tool_name:
                return tool
        return None

    def _registered_tool_card(
        self,
        agent: Any,
        tool_name: str,
    ) -> tuple[bool, Any | None]:
        """Return an authoritative registered card without refreshing MCP lists.

        The boolean distinguishes a successful negative lookup from an
        unavailable registry. Callers must fail closed when the registry cannot
        be read; otherwise a transient metadata failure could bypass a gate.
        """
        ability_manager = getattr(agent, "ability_manager", None)
        if ability_manager is None:
            return False, None

        getter = getattr(ability_manager, "get", None)
        if callable(getter):
            try:
                return True, getter(tool_name)
            except Exception as exc:  # noqa: BLE001 - lookup failure is deny
                logger.warning(
                    "%s failed to get registered tool card name=%s error=%s",
                    _LOG_PREFIX,
                    tool_name,
                    exc,
                )
                return False, None

        lister = getattr(ability_manager, "list", None)
        if callable(lister):
            try:
                return True, self._tool_by_name(lister(), tool_name)
            except Exception as exc:  # noqa: BLE001 - lookup failure is deny
                logger.warning(
                    "%s failed to list registered tool cards name=%s error=%s",
                    _LOG_PREFIX,
                    tool_name,
                    exc,
                )
        return False, None

    @staticmethod
    def _reject_tool_not_available(ctx: AgentCallbackContext, tool_name: str) -> None:
        """Short-circuit a forged/stale direct call with a normal ToolMessage."""
        from openjiuwen.core.foundation.llm import ToolMessage

        message = (
            f"[TOOL_NOT_AVAILABLE] Tool '{tool_name}' is not available "
            "in the current skill context."
        )
        inputs = getattr(ctx, "inputs", None)
        tool_call = getattr(inputs, "tool_call", None)
        tool_call_id = str(getattr(tool_call, "id", "") or "")
        mark_skipped(ctx)
        # 拒绝执行 ≠ 成功：产出统一 schema dict（对齐 read_file_validation.
        # reject_read_file 模式）。纯文本会被归一 rail 判为 success——skip 只跳过
        # 工具执行体，AFTER_TOOL_CALL 链照常执行。
        inputs.tool_result = {
            "status": "error",
            "success": False,
            "error_code": "tool_not_available",
            "error_message": message,
            "error": message,
            "display": message,
        }
        inputs.tool_msg = ToolMessage(content=message, tool_call_id=tool_call_id)

    async def _skill_gate_blocks_direct_call(
        self,
        ctx: AgentCallbackContext,
        tool_name: str,
    ) -> bool:
        """Revalidate a declared gate immediately before direct execution."""
        cached_card = self._tool_by_name(
            getattr(self, "_cached_all_tool_infos", ()),
            tool_name,
        )
        agent = self._resolve_runtime_agent(ctx)
        lookup_succeeded, live_card = self._registered_tool_card(agent, tool_name)
        if not lookup_succeeded:
            return True
        declared, required_skill = _required_skill_requirement(
            live_card if live_card is not None else cached_card
        )
        if not declared:
            return False
        return (
            live_card is None
            or tool_name in self._current_disabled_tools()
            or required_skill is None
            or required_skill != self._current_active_skill()
        )

    def set_office_claw_active_tool_ids(
        self,
        tool_ids: Iterable[str] | None,
        *,
        delivery_thread_id: str | None = None,
        invocation_id: str | None = None,
    ) -> None:
        """Publish or clear this rail's OfficeClaw request-scoped allowlist."""
        if tool_ids is None:
            self._office_claw_active_tool_ids = None
            self._office_claw_delivery_thread_id = None
            self._office_claw_invocation_id = None
            return
        self._office_claw_active_tool_ids = frozenset(
            str(tool_id).strip() for tool_id in tool_ids if str(tool_id).strip()
        )
        thread = str(delivery_thread_id or "").strip()
        inv = str(invocation_id or "").strip()
        self._office_claw_delivery_thread_id = thread or None
        self._office_claw_invocation_id = inv or None

    @contextmanager
    def _bind_deepresearch_context(self, tool_name: str) -> Iterator[None]:
        provider = self._deepresearch_context_provider
        if provider is None or tool_name not in _DEEPRESEARCH_CONTEXT_TOOLS:
            yield
            return

        from jiuwenswarm.agents.harness.common.tools.deepresearch import (
            push_deepresearch_route,
            reset_deepresearch_route,
        )
        from jiuwenswarm.common.local_env_config import (
            bind_agent_env_ns,
            bind_task_env_overlay,
            build_effective_env_overlay,
            reset_agent_env_ns,
            reset_task_env_overlay,
        )
        from jiuwenswarm.server.runtime.tenant_context import (
            bind_workspace_key,
            reset_workspace_key,
        )

        route = provider()
        service_id = str(route.get("service_id") or "default")
        agent_id = str(route.get("agent_id") or "default")
        workspace_key = str(route.get("workspace_key") or "default")
        with ExitStack() as cleanup:
            ns_token = bind_agent_env_ns(service_id, agent_id)
            cleanup.callback(reset_agent_env_ns, ns_token)
            wk_token = bind_workspace_key(workspace_key)
            cleanup.callback(reset_workspace_key, wk_token)
            overlay_token = bind_task_env_overlay(
                build_effective_env_overlay(
                    service_id=service_id,
                    agent_id=agent_id,
                )
            )
            cleanup.callback(reset_task_env_overlay, overlay_token)
            route_token = push_deepresearch_route(
                request_id=str(route.get("request_id") or ""),
                channel_id=str(route.get("channel_id") or ""),
                session_id=str(route.get("session_id") or ""),
                service_id=service_id,
                agent_id=agent_id,
                workspace_key=workspace_key,
                todo_tool_provider=route.get("todo_tool_provider"),
                todo_owner_required=route.get("todo_owner_required", False),
                output_dir=str(route.get("output_dir") or ""),
            )
            cleanup.callback(reset_deepresearch_route, route_token)
            yield

    # ------------------------------------------------------------------
    # Model name resolution & enable check
    # ------------------------------------------------------------------

    @staticmethod
    def _resolve_model_name_from_ctx(ctx: AgentCallbackContext | None) -> str:
        """Read the effective model name for the current invoke."""
        if ctx is None:
            return ""
        agent = getattr(ctx, "agent", None)
        if agent is None:
            return ""

        direct_name = str(getattr(agent, "model_name", "") or "").strip()
        if direct_name:
            return direct_name

        config = getattr(agent, "_config", None)
        if config is not None:
            name = str(getattr(config, "model_name", "") or "").strip()
            if name:
                return name

        react_agent = (
            getattr(agent, "_react_agent", None)
            or getattr(agent, "react_agent", None)
        )
        if react_agent is not None:
            react_config = getattr(react_agent, "_config", None)
            if react_config is not None:
                name = str(getattr(react_config, "model_name", "") or "").strip()
                if name:
                    return name

        deep_config = getattr(agent, "deep_config", None)
        if deep_config is not None:
            model = getattr(deep_config, "model", None)
            model_config = (
                getattr(model, "model_config", None) if model is not None else None
            )
            name = str(getattr(model_config, "model_name", "") or "").strip()
            if name:
                return name
        return ""

    def _resolve_model_name_for_ctx(self, ctx: AgentCallbackContext | None) -> str:
        """Resolve model name from ctx, falling back to cached name."""
        name = self._resolve_model_name_from_ctx(ctx)
        if name:
            self._cached_model_name = name
            return name
        return self._cached_model_name

    def _is_lazy_load_enabled_for_model(self, model_name: str) -> bool:
        """Empty whitelist = all models; otherwise substring match."""
        if not self._enable_for_models:
            return True
        if not model_name:
            return False
        lowered = model_name.lower()
        return any(pattern in lowered for pattern in self._enable_for_models)

    def _lazy_load_active_for_ctx(self, ctx: AgentCallbackContext | None) -> bool:
        if not self.enabled:
            return False
        model_name = self._resolve_model_name_for_ctx(ctx)
        if not self._is_lazy_load_enabled_for_model(model_name):
            if model_name != self._bypass_logged_model:
                self._bypass_logged_model = model_name
                logger.info(
                    "%s lazy load bypassed for model=%s enable_for_models=%s",
                    _LOG_PREFIX,
                    model_name,
                    self._enable_for_models,
                )
            return False
        self._bypass_logged_model = None
        return True

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    def update_agent_card_id(self, card_id: str | None) -> None:
        """Update session card id and invalidate cached meta tools."""
        resolved = str(card_id or "").strip() or None
        if resolved and resolved != self.agent_card_id:
            self.agent_card_id = resolved
            self._meta_tools = None
            self._meta_active = False

    def init(self, agent: Any) -> None:
        # ``AgentCard.id`` is a persistence identity shared by every session
        # adapter for the same agent. Constructor already receives a
        # session-scoped owner id (``{card}_s_{session}``). Overwriting it with
        # the shared card id collapses ``invoke_tool`` / ``tools_search`` onto
        # one process-global resource_mgr entry — last session's rail (and its
        # OfficeClaw pin) then serves every concurrent session.
        if not self.agent_card_id:
            card = getattr(agent, "card", None)
            resolved_card_id = str(getattr(card, "id", "") or "").strip() or None
            self.update_agent_card_id(resolved_card_id)
        self._deep_agent = agent
        self._runtime_agent = agent
        # init() 注入的是持有 ``deep_config`` 的 DeepAgent；``_deep_agent`` 会在
        # _resolve_runtime_agent 里被 ctx.agent（可能是包装对象）覆盖，这里单独
        # 留一份稳定引用给模型能力判定使用。
        self._config_agent = agent
        self.invalidate_deferred_tool_cache()

    def uninit(self, agent: Any) -> None:
        self._set_meta_tools_active(False)
        self._remove_navigation_section(agent)
        self._deep_agent = None
        self._runtime_agent = None
        self._config_agent = None
        self._meta_tools = None

    def invalidate_deferred_tool_cache(self) -> None:
        """Clear deferred tool caches and nav fingerprint (after agent rebind/reload).

        Fingerprint must drop with the caches: a rebind/reload may install a
        blank ``SystemPromptBuilder`` while this rail instance (and an old
        fingerprint) survive. Leaving the fingerprint set would skip rewriting
        ``TOOL_NAVIGATION`` into the new builder.
        """
        self._cached_all_tool_infos = []
        self._cached_deferred_tool_infos = []
        self._navigation_name_fingerprint = None
        # 缓存已清空，下次填充按"首次"触发 allowlist listener（CR-13）。
        self._last_prompt_allowlist = None

    def _resolve_runtime_agent(
        self,
        ctx: AgentCallbackContext | None = None,
    ) -> Any:
        """Resolve the agent whose ability_manager is authoritative."""
        agent = None
        if ctx is not None:
            agent = getattr(ctx, "agent", None)
        if agent is None:
            agent = self._runtime_agent
        if agent is None:
            agent = self._deep_agent
        if agent is not None and agent is not self._deep_agent:
            logger.debug(
                "%s runtime agent swap old_id=%s new_id=%s",
                _LOG_PREFIX,
                id(self._deep_agent),
                id(agent),
            )
            self._deep_agent = agent
            self.invalidate_deferred_tool_cache()
        return agent

    def _native_image_input_enabled(self, agent: Any = None) -> bool:
        """当前模型是否原生接收图片像素。

        ``deep_config.enable_read_image_multimodal`` 由当前模型能力解析得出，
        是单一真源。该值开启时视觉理解工具（VQA/image_reading）只是降级替代，
        必须从模型可见工具中移除并在调用点拦截。

        注意：``ctx.agent`` 可能是包装对象，不持有 ``deep_config``；而
        ``init()`` 注入的 agent 与 MultimodalImageRail 用的是同一个 DeepAgent，
        那里才有每次请求刷新的 ``deep_config``。``_deep_agent`` 会被
        ``_resolve_runtime_agent`` 改写成运行期 agent，因此优先用
        ``_config_agent`` 这个稳定引用。
        """
        candidates: list[Any] = [
            getattr(self, "_config_agent", None),
            self._deep_agent,
            self._runtime_agent,
        ]
        if agent is not None:
            candidates.append(agent)
        for candidate in candidates:
            if candidate is None:
                continue
            owners = (
                candidate,
                getattr(candidate, "react_agent", None),
                getattr(candidate, "_react_agent", None),
            )
            for owner in owners:
                if owner is None:
                    continue
                deep_config = getattr(owner, "deep_config", None) or getattr(
                    owner, "_deep_config", None
                )
                if deep_config is None:
                    continue
                value = getattr(deep_config, "enable_read_image_multimodal", None)
                if isinstance(value, bool):
                    return value
        return False

    def _native_image_pixels_sent(self, agent: Any = None) -> bool:
        """原生看图且本次请求真的发出了像素（披露面 / 拦截点的统一判据）。

        只看能力位会误拦"模型能看图、但这次图没发出去"的场景——那时视觉工具是
        唯一兜底，拦掉就只能拿 OCR 文本作答。张数由
        ``MultimodalImageRail.before_model_call`` 每轮写入。
        """

        if not self._native_image_input_enabled(agent):
            return False
        # 张数写在 agent 实例上（invoke_tool 执行时没有 rail ctx）。ctx.agent 通常是
        # 包装对象、不持有能力与张数，因此按能力解析同一套候选逐个读，取最大值。
        candidates = [
            agent,
            getattr(self, "_config_agent", None),
            getattr(self, "_deep_agent", None),
            getattr(self, "_runtime_agent", None),
        ]
        return any(
            native_images_sent(agent=candidate) > 0
            for candidate in candidates
            if candidate is not None
        )

    async def before_tool_call(self, ctx: AgentCallbackContext) -> None:
        """Enforce skill gates, then bind trusted direct-tool context."""
        inputs = getattr(ctx, "inputs", None)
        tool_call = getattr(inputs, "tool_call", None)
        tool_name = str(
            getattr(inputs, "tool_name", "")
            or getattr(tool_call, "name", "")
            or ""
        ).strip()
        if tool_name and await self._skill_gate_blocks_direct_call(ctx, tool_name):
            self._reject_tool_not_available(ctx, tool_name)
            return
        if tool_name not in _DEEPRESEARCH_DIRECT_CONTEXT_TOOLS:
            return
        manager = self._bind_deepresearch_context(tool_name)
        manager.__enter__()
        tool_call_id = str(getattr(tool_call, "id", "") or id(inputs))
        bindings = ctx.extra.setdefault(_EAGER_DEEPRESEARCH_BINDINGS_KEY, {})
        bindings[tool_call_id] = manager

    async def after_tool_call(self, ctx: AgentCallbackContext) -> None:
        """Release DeepResearch bindings, then stop identical failure loops.

        The failure-loop guard is observation-only and must never block the
        cleanup below (or the tool lifecycle): it runs after the release and
        swallows its own exceptions.
        """
        inputs = getattr(ctx, "inputs", None)
        tool_call = getattr(inputs, "tool_call", None)
        tool_name = str(
            getattr(inputs, "tool_name", "")
            or getattr(tool_call, "name", "")
            or ""
        ).strip()
        if tool_name in _DEEPRESEARCH_DIRECT_CONTEXT_TOOLS:
            tool_call_id = str(getattr(tool_call, "id", "") or id(inputs))
            bindings = ctx.extra.get(_EAGER_DEEPRESEARCH_BINDINGS_KEY, {})
            manager = bindings.pop(tool_call_id, None) if isinstance(bindings, dict) else None
            if not bindings:
                ctx.extra.pop(_EAGER_DEEPRESEARCH_BINDINGS_KEY, None)
            if manager is not None:
                manager.__exit__(None, None, None)
        await self._stop_repeated_tool_failure(ctx)
        await self._stop_repeated_terminal_result(ctx)

    def _failure_loop_policy(self) -> tuple[bool, int]:
        """Resolve (enabled, threshold) once; defaults apply when config is absent."""
        if self._failure_loop_enabled is None:
            enabled, threshold = _read_failure_loop_config()
            self._failure_loop_enabled = enabled
            self._failure_loop_threshold = threshold
        return bool(self._failure_loop_enabled), int(self._failure_loop_threshold)

    @staticmethod
    def _failure_loop_key(ctx: AgentCallbackContext) -> tuple[str, str]:
        """Return (target_tool_name, canonical_arguments) for this call.

        ``invoke_tool`` calls are keyed by the deferred target they proxy;
        direct calls are keyed by the tool that ran. The top-level
        ``requestId`` is dropped from the digest: it is an idempotency marker
        that is regenerated on every retry, so keeping it would make each
        retry a new call and the streak would never reach the threshold.
        Nested references (``target.clientRef`` etc.) stay in the digest
        because they can identify the operated object.
        """
        inputs = getattr(ctx, "inputs", None)
        tool_call = getattr(inputs, "tool_call", None)
        tool_name = str(
            getattr(inputs, "tool_name", "")
            or getattr(tool_call, "name", "")
            or ""
        ).strip()
        arguments: Any = getattr(tool_call, "arguments", None)
        if isinstance(arguments, str):
            parsed = _try_parse_json_dict(arguments)
            if parsed is not None:
                arguments = parsed
        target_name = tool_name
        target_arguments = arguments
        if tool_name == "invoke_tool" and isinstance(arguments, dict):
            target_name = str(arguments.get("tool_name") or tool_name).strip()
            target_arguments = arguments.get("arguments") or {}
        if isinstance(target_arguments, str):
            # invoke_tool 的内层参数可能是 JSON 文本；先解析再剥标记，
            # 否则字符串比对会让每次重试都成为新参数。
            parsed_target = _try_parse_json_dict(target_arguments)
            if parsed_target is not None:
                target_arguments = parsed_target
        target_arguments = _strip_volatile_argument_keys(target_arguments)
        try:
            digest = json.dumps(
                target_arguments,
                sort_keys=True,
                ensure_ascii=False,
                default=str,
            )
        except (TypeError, ValueError):
            digest = str(target_arguments)
        return target_name, digest

    def _failure_loop_output(self, tool_name: str, count: int, error_text: str) -> str:
        if str(self.language or "").lower().startswith("en"):
            return (
                f"Tool {tool_name} returned the same error {count} times in a row; "
                "this round has been stopped to avoid more ineffective retries. "
                f"Last error: {error_text}. Fix the underlying issue first, "
                "then start a new request."
            )
        return (
            f"工具 {tool_name} 连续 {count} 次返回相同错误，本轮已停止以免继续无效重试。"
            f"最后一次错误：{error_text}。请先处理该问题，再新开一轮请求重试。"
        )

    async def _stop_repeated_tool_failure(self, ctx: AgentCallbackContext) -> None:
        """Force-finish after the same tool+args+error repeats to the threshold.

        Observation-only: any internal failure is logged and swallowed so the
        tool lifecycle (in particular DeepResearch binding release) is never
        blocked by this guard.
        """
        try:
            self._enforce_repeated_tool_failure(ctx)
        except Exception:
            logger.warning(
                "%s failure-loop guard skipped; keep tool result unchanged",
                _LOG_PREFIX,
                exc_info=True,
            )

    def _enforce_repeated_tool_failure(self, ctx: AgentCallbackContext) -> None:
        enabled, threshold = self._failure_loop_policy()
        if not enabled:
            return
        extra = getattr(ctx, "extra", None)
        if not isinstance(extra, dict) or extra.get(_FAILURE_LOOP_TRIPPED_KEY):
            return
        inputs = getattr(ctx, "inputs", None)
        if inputs is None:
            return
        failed, error_text = _unwrap_tool_failure(getattr(inputs, "tool_result", None))
        target_name, digest = self._failure_loop_key(ctx)
        store = extra.get(_FAILURE_LOOP_EXTRA_KEY)
        if not isinstance(store, dict):
            store = {}
            extra[_FAILURE_LOOP_EXTRA_KEY] = store
        key = f"{target_name}:{digest}"
        if not failed:
            store.pop(key, None)
            return
        raw_error = error_text or "unknown error"
        # Compare the full error via digest: a 300-char display prefix could
        # otherwise treat two different errors as the same one and stop early.
        error_digest = hashlib.sha256(
            raw_error.encode("utf-8", "replace")
        ).hexdigest()
        display_error = raw_error[:_FAILURE_LOOP_ERROR_MAX_CHARS]
        # Failures raised inside the same ReAct iteration were all requested in
        # one model turn, so the model has not seen any of these errors yet.
        # Count the whole batch as one attempt; otherwise N parallel copies of a
        # bad call trip the guard before the model gets a chance to correct it.
        iteration = _react_iteration_of(ctx)
        entry = store.get(key, (0, "", "", None))
        count, last_digest, last_error = entry[0], entry[1], entry[2]
        last_iteration = entry[3] if len(entry) > 3 else None
        if last_digest != error_digest:
            # A new error is new information, not a stuck loop.
            count = 0
            last_digest = error_digest
            last_error = display_error
            last_iteration = None
        if iteration is None or iteration != last_iteration:
            count += 1
        store[key] = (count, last_digest, last_error, iteration)
        if count < threshold:
            return
        extra[_FAILURE_LOOP_TRIPPED_KEY] = True
        logger.warning(
            "%s terminal tool failure loop: tool=%s count=%s error=%s",
            _LOG_PREFIX,
            target_name,
            count,
            last_error,
        )
        finish = getattr(ctx, "request_force_finish", None)
        if callable(finish):
            finish(
                {
                    "output": self._failure_loop_output(target_name, count, last_error),
                    "result_type": "answer",
                }
            )

    def _terminal_loop_policy(self) -> tuple[bool, int]:
        """Resolve (enabled, threshold) once; defaults apply when config is absent."""
        if self._terminal_loop_enabled is None:
            enabled, threshold = _read_terminal_loop_config()
            self._terminal_loop_enabled = enabled
            self._terminal_loop_threshold = threshold
        return bool(self._terminal_loop_enabled), int(self._terminal_loop_threshold)

    def _terminal_loop_output(self, tool_name: str, count: int) -> str:
        if str(self.language or "").lower().startswith("en"):
            return (
                f"Tool {tool_name} returned an already-satisfied (terminal) result "
                f"{count} times in a row; this round has been stopped because "
                "repeating the same operation cannot produce anything new. "
                "Files already generated remain available."
            )
        return (
            f"工具 {tool_name} 连续 {count} 次返回相同的终态结果（操作已完成），"
            "本轮已停止，因为重复执行不会产生新结果。已生成的文件可正常使用。"
        )

    def _terminal_loop_sid(self, ctx: AgentCallbackContext) -> str:
        extra = getattr(ctx, "extra", None)
        if isinstance(extra, dict):
            sid = extra.get("__jiuwenswarm_session_id__")
            if sid:
                return str(sid)
        session = getattr(ctx, "session", None)
        sid = getattr(session, "session_id", None)
        return str(sid) if sid else "default"

    def _reset_terminal_loop_state(self, ctx: AgentCallbackContext) -> None:
        """Drop per-session counters at the start of a new user turn."""
        sids = {self._terminal_loop_sid(ctx)}
        conversation_id = getattr(getattr(ctx, "inputs", None), "conversation_id", None)
        if conversation_id:
            sids.add(str(conversation_id))
        for store_key in [
            key
            for key in self._terminal_loop_counts
            if key[0] in sids
        ]:
            del self._terminal_loop_counts[store_key]
        self._terminal_loop_tripped.difference_update(
            key for key in self._terminal_loop_tripped if key[0] in sids
        )

    async def _stop_repeated_terminal_result(self, ctx: AgentCallbackContext) -> None:
        """Force-finish after the same tool+args returns a terminal result again.

        A deduplicated ``send_file_to_user`` is a *success* with terminal
        semantics, so the failure-loop guard never sees it. Without this guard
        the model can keep re-calling the tool until ``max_iterations``, which
        is what let a turn look stuck forever.
        """
        try:
            self._enforce_repeated_terminal_result(ctx)
        except Exception:
            logger.warning(
                "%s terminal-result loop guard skipped; keep tool result unchanged",
                _LOG_PREFIX,
                exc_info=True,
            )

    def _enforce_repeated_terminal_result(self, ctx: AgentCallbackContext) -> None:
        enabled, threshold = self._terminal_loop_policy()
        if not enabled:
            return
        inputs = getattr(ctx, "inputs", None)
        if inputs is None:
            return
        if not is_terminal_tool_result(getattr(inputs, "tool_result", None)):
            return
        target_name, digest = self._failure_loop_key(ctx)
        key = f"{target_name}:{digest}"
        sid = self._terminal_loop_sid(ctx)
        store_key = (sid, key)
        if store_key in self._terminal_loop_tripped:
            return
        # Parallel calls in one ReAct iteration were all requested before the
        # model saw any result; count the batch as one attempt.
        iteration = _react_iteration_of(ctx)
        count, last_iteration = self._terminal_loop_counts.get(store_key, (0, None))
        if iteration is None or iteration != last_iteration:
            count += 1
        self._terminal_loop_counts[store_key] = (count, iteration)
        if count < threshold:
            return
        self._terminal_loop_tripped.add(store_key)
        logger.warning(
            "%s terminal tool result loop: tool=%s count=%s",
            _LOG_PREFIX,
            target_name,
            count,
        )
        finish = getattr(ctx, "request_force_finish", None)
        if callable(finish):
            finish(
                {
                    "output": self._terminal_loop_output(target_name, count),
                    "result_type": "answer",
                }
            )

    # ------------------------------------------------------------------
    # Meta tool management
    # ------------------------------------------------------------------

    def _meta_tool_scope_id(self) -> str | None:
        """Session/subagent scope for meta tool resource ids."""
        return self.agent_card_id or (
            str(self.agent_id or "").strip() or None
        )

    @staticmethod
    def _legacy_meta_tool_ids(
        tool: Any, tenant_agent_id: str | None
    ) -> set[str]:
        """Unqualified or tenant-scoped ids that must not shadow session tools."""
        base = str(getattr(type(tool), "TOOL_ID", "") or "").strip()
        if not base:
            return set()
        legacy = {base}
        if tenant_agent_id:
            legacy.add(f"{base}_{tenant_agent_id}")
        return legacy

    def _meta_tool_instances(self) -> list[Any]:
        if self._meta_tools is None:
            scope_id = self._meta_tool_scope_id()
            self._meta_tools = [
                ToolsSearchTool(
                    self._search_tools,
                    language=self.language,
                    agent_card_id=scope_id,
                ),
                InvokeToolTool(
                    self._invoke_target_tool,
                    language=self.language,
                    agent_card_id=scope_id,
                ),
            ]
        return self._meta_tools

    def _meta_tool_names(self) -> set[str]:
        """tools_search / invoke_tool 的名称集合。"""
        names: set[str] = set()
        for tool in self._meta_tool_instances():
            name = str(getattr(getattr(tool, "card", None), "name", "") or "")
            if name:
                names.add(name)
        return names

    def _register_meta_tool_in_resource_mgr(self, tool: Any) -> None:
        """Register or replace session-scoped meta tool in resource_mgr."""
        qualified_id = str(tool.card.id)
        for stale_id in self._legacy_meta_tool_ids(tool, self.agent_id):
            if stale_id != qualified_id:
                try:
                    Runner.resource_mgr.remove_tool(stale_id)
                except Exception as exc:
                    logger.debug(
                        "%s failed to remove stale meta tool %s: %s",
                        _LOG_PREFIX,
                        stale_id,
                        exc,
                    )
        try:
            Runner.resource_mgr.remove_tool(qualified_id)
        except Exception as exc:
            logger.debug(
                "%s failed to remove meta tool %s before re-add: %s",
                _LOG_PREFIX,
                qualified_id,
                exc,
            )
        Runner.resource_mgr.add_tool(tool)
        self._owned_tool_ids.add(qualified_id)

    def _set_meta_tools_active(self, active: bool) -> None:
        if active == self._meta_active or self._deep_agent is None:
            return

        self._meta_active = active
        ability_manager = getattr(self._deep_agent, "ability_manager", None)

        for tool in self._meta_tool_instances():
            if active:
                try:
                    self._register_meta_tool_in_resource_mgr(tool)
                except Exception as exc:
                    logger.warning(
                        "%s failed to add meta tool resource %s: %s",
                        _LOG_PREFIX,
                        tool.card.id,
                        exc,
                    )
                if ability_manager is not None:
                    try:
                        existing = ability_manager.get(tool.card.name)
                        if existing is not None:
                            ability_manager.remove(tool.card.name)
                        ability_manager.add(tool.card)
                    except Exception as exc:
                        logger.warning(
                            "%s failed to add meta tool card %s: %s",
                            _LOG_PREFIX,
                            tool.card.name,
                            exc,
                        )
                continue

            if ability_manager is not None:
                try:
                    ability_manager.remove(tool.card.name)
                except Exception as exc:
                    logger.warning(
                        "%s failed to remove meta tool card %s: %s",
                        _LOG_PREFIX,
                        tool.card.name,
                        exc,
                    )
            if tool.card.id not in self._owned_tool_ids:
                continue
            try:
                Runner.resource_mgr.remove_tool(tool.card.id)
            except Exception as exc:
                logger.warning(
                    "%s failed to remove meta tool resource %s: %s",
                    _LOG_PREFIX,
                    tool.card.id,
                    exc,
                )
            self._owned_tool_ids.discard(tool.card.id)

        if not active:
            self.invalidate_deferred_tool_cache()

    # ------------------------------------------------------------------
    # Rail hooks
    # ------------------------------------------------------------------

    _last_filter_log_key: tuple | None = None

    async def before_invoke(self, ctx: AgentCallbackContext) -> None:
        """Register meta tools when active; cache deferred tools for navigation."""
        extra = getattr(ctx, "extra", None)
        if isinstance(extra, dict):
            extra.pop(_FAILURE_LOOP_EXTRA_KEY, None)
            extra.pop(_FAILURE_LOOP_TRIPPED_KEY, None)
            extra.pop(_TERMINAL_LOOP_EXTRA_KEY, None)
            extra.pop(_TERMINAL_LOOP_TRIPPED_KEY, None)
        self._reset_terminal_loop_state(ctx)
        if getattr(ctx, "agent", None) is not None:
            self._runtime_agent = ctx.agent
        self._resolve_runtime_agent(ctx)
        active = self._lazy_load_active_for_ctx(ctx)
        self._set_meta_tools_active(active)
        if not active:
            return

        await self._refresh_deferred_tool_cache()

        logger.info(
            "%s invoke total=%s eager=%s deferred=%s",
            _LOG_PREFIX,
            len(self._cached_all_tool_infos),
            len(self.eager_tools),
            len(self._cached_deferred_tool_infos),
        )

    async def before_model_call(self, ctx: AgentCallbackContext) -> None:
        """Always enforce skill gates; optionally apply progressive loading."""
        lazy_load_active = self._lazy_load_active_for_ctx(ctx)
        if getattr(ctx, "agent", None) is not None:
            self._runtime_agent = ctx.agent
        agent = self._resolve_runtime_agent(ctx)
        if lazy_load_active:
            await self._refresh_deferred_tool_cache_if_stale()
        else:
            self._remove_navigation_section(agent)
        disabled = self._current_disabled_tools()
        if lazy_load_active and any(
            str(getattr(tool, "name", "") or "") in disabled
            for tool in self._cached_deferred_tool_infos
        ):
            # Blacklist can change via DisabledToolsRail hot-reload without
            # ability_manager membership flipping in a way the stale check sees.
            await self._refresh_deferred_tool_cache()

        inputs = getattr(ctx, "inputs", None)
        if inputs is None:
            return

        tools = getattr(inputs, "tools", None)
        if not isinstance(tools, list):
            return

        original_count = len(tools)
        active_skill = self._current_active_skill()
        # 绕过 lazy load 时 meta 工具已从 resource_mgr 卸载，但 inputs.tools 里
        # 仍带着它们；模型调用会得到 "Ability not found: invoke_tool"。直接从
        # schema 摘掉，避免一次必然失败的往返。
        unavailable_meta = set() if lazy_load_active else self._meta_tool_names()
        # 名单比较统一小写归一（CR-14）：与 deferred 池排除、反查、invoke
        # 代理同一策略，避免配置侧大小写差异造成可见性判定分裂。
        protected_lowered = {item.lower() for item in self._protected_eager_tools}
        active_gated_names: list[str] = []
        filtered_tools = []
        for tool in tools:
            name = str(getattr(tool, "name", "") or "")
            lookup_succeeded, live_card = self._registered_tool_card(agent, name)
            if not lookup_succeeded or live_card is None:
                continue
            declared, required_skill = _required_skill_requirement(live_card)
            if name in disabled:
                continue
            if name in unavailable_meta:
                continue
            if declared:
                if (
                    live_card is not None
                    and required_skill is not None
                    and required_skill == active_skill
                ):
                    filtered_tools.append(tool)
                    if name not in active_gated_names:
                        active_gated_names.append(name)
                continue
            if lazy_load_active and name.lower() in protected_lowered:
                # BUG20261117410859 注册即可见 floor。request-scoped MCP（pptx-mcp
                # 等）与交付/委派类工具由通道按会话状态注册，注册即代表该会话需要；
                # 懒加载裁剪使模型意图与 schema 脱节，会退化成无进展空转直到
                # agent_ras 熔断（OA.05000060）。保护名单优先于 eager 交集；
                # declared（required_skill）工具不走 floor，保持既有技能门控
                # 路径（激活才可见可调用），保证"可见 ⟺ 可直接调用"。
                # DisabledToolsRail 黑名单仍最高优先。
                filtered_tools.append(tool)
                continue
            if (
                not lazy_load_active
                or name in self.eager_tools
                or name == _PINNED_SCHEMA_TOOL_NAME
            ):
                filtered_tools.append(tool)
        if lazy_load_active:
            # Canonical eager order — never follow ability_manager / MCP rebind order.
            # Mid-task send_file_to_user <-> tools_search swaps break LLM prefix cache.
            # _order_tools_by_name_list emits every name in the key, so floor-ranked
            # (BUG20261117410859) and pinned tools must be keyed here too — a kept
            # tool missing from the key is silently dropped by the ordering step.
            # key 匹配大小写不敏感（CR-16）：floor 分支按小写命中，名单项
            # 大小写与注册名失配时不得在此被静默丢出 schema。
            ordered_names = list(
                dict.fromkeys(
                    [
                        *self.eager_tools,
                        *self._protected_eager_tools_order,
                        *active_gated_names,
                    ]
                )
            )
            if _PINNED_SCHEMA_TOOL_NAME not in ordered_names:
                ordered_names.append(_PINNED_SCHEMA_TOOL_NAME)
            inputs.tools = self._order_tools_by_name_list(
                filtered_tools,
                ordered_names,
            )
        else:
            inputs.tools = filtered_tools

        input_tool_names = set()
        for tool in tools:
            input_tool_names.add(str(getattr(tool, "name", "") or ""))
        eager_tool_names = set()
        for tool in inputs.tools:
            eager_tool_names.add(str(getattr(tool, "name", "") or ""))
        removed = sorted(input_tool_names - eager_tool_names)

        filter_log_key = (tuple(sorted(eager_tool_names)), tuple(removed), disabled)
        log = logger.debug if filter_log_key == self._last_filter_log_key else logger.info
        self._last_filter_log_key = filter_log_key
        log(
            "%s filter tools %s -> %s removed=%s disabled=%s",
            _LOG_PREFIX,
            original_count,
            len(inputs.tools),
            removed,
            sorted(disabled),
        )

        if lazy_load_active:
            await self._add_navigation_section(ctx)

    def _order_tools_by_eager_list(self, tools: list[Any]) -> list[Any]:
        """Stable-sort filtered tools to match ``self.eager_tools`` order."""
        return self._order_tools_by_name_list(tools, self.eager_tools)

    @staticmethod
    def _order_tools_by_name_list(
        tools: list[Any], ordered_names: Iterable[str]
    ) -> list[Any]:
        """Stable-sort filtered tools to match an explicit canonical order.

        key 匹配小写归一（CR-16）：排序 key 携带配置名单原始大小写，schema
        工具是注册卡片名——floor 分支已按小写命中保留工具，此处若精确匹配
        会把失配工具静默丢出 schema（deferred 池同刻排除 → 全失联）。
        输出保持工具的注册名（schema 不得出现注册面之外的名字）。
        """
        by_name: dict[str, Any] = {}
        for tool in tools:
            name = str(getattr(tool, "name", "") or "")
            key = name.lower()
            if key and key not in by_name:
                by_name[key] = tool
        return [
            by_name[name.lower()]
            for name in ordered_names
            if name.lower() in by_name
        ]

    def _visible_deferred_tool_infos(self, agent: Any = None) -> list[Any]:
        """返回导航 / 搜索可见的按需工具。

        视觉理解工具**不再从披露面摘除**：原生看图只覆盖"已随消息提供像素"的本地图，
        远程图片 / 未提供的本地图仍需 VQA / OCR 兜底。一刀切摘除会让模型连远程图片
        都查不到工具。重复调用改由 ``invoke_tool`` / ``before_tool_call`` 按目标图片
        逐一拦截。
        """

        return list(self._cached_deferred_tool_infos)

    def _vision_tool_target_provided(
        self, tool_name: str, arguments: Any = None, agent: Any = None
    ) -> bool:
        """视觉工具的目标图片是否**全部**已在最终窗口随消息提供像素。

        ``arguments`` 缺省 / 远程 URL / 未提供像素的本地目标都返回 False（放行）——
        那正是保留的兜底路径，不能既拦调用又让模型拿不到图。
        """

        if not is_vision_tool(tool_name) or not self._native_image_pixels_sent(agent):
            return False
        # provided 快照与 native_images_sent 同口径镜像在 agent 树上；按同一候选集
        # 逐个读，命中权威快照即停止（空列表 = 这次确实没有像素 → 放行）。
        for candidate in (
            agent,
            getattr(self, "_config_agent", None),
            getattr(self, "_deep_agent", None),
            getattr(self, "_runtime_agent", None),
        ):
            provided = provided_image_paths(agent=candidate)
            if provided is None:
                continue
            if not provided:
                return False
            return vision_tool_targets_all_provided(tool_name, arguments, provided)
        return False

    @staticmethod
    def _deferred_name_fingerprint(tools: list[Any]) -> frozenset[str]:
        """Return a name-only fingerprint for TOOL_NAVIGATION cache stability.

        Description-only changes intentionally do not rewrite the navigation
        section; ``tools_search`` remains the source of truth for live schemas.
        """
        names = set()
        for tool in tools:
            name = str(getattr(tool, "name", "") or "").strip()
            if name:
                names.add(name)
        return frozenset(names)

    # ------------------------------------------------------------------
    # Navigation prompt
    # ------------------------------------------------------------------

    async def _add_navigation_section(self, ctx: AgentCallbackContext) -> None:
        """Add tool navigation prompt section when deferred *names* change.

        OfficeClaw request-scoped MCP rebinds swap tool ids while keeping names.
        Instance caches still refresh via ``_refresh_deferred_tool_cache_if_stale``;
        the system TOOL_NAVIGATION text must stay frozen across id-only churn.

        Fingerprint match alone is not enough to skip: DeepAgent hot-reload can
        rebuild a blank ``SystemPromptBuilder`` while preserving this rail (and
        its fingerprint). Mirror agent-core ContextAssembleRail: only early-return
        when the *current* builder still has the section.
        """
        if ctx.agent is None:
            return

        spb = getattr(ctx.agent, "system_prompt_builder", None)
        visible_tools = self._visible_deferred_tool_infos(ctx.agent)
        name_fp = self._deferred_name_fingerprint(visible_tools)
        section_present = bool(
            spb is not None
            and hasattr(spb, "has_section")
            and spb.has_section(SectionName.TOOL_NAVIGATION)
        )
        if (
            self._navigation_name_fingerprint is not None
            and name_fp == self._navigation_name_fingerprint
            and section_present
        ):
            return

        navigation_section = await self._build_navigation_section()
        if navigation_section is None:
            # Empty deferred set: clear fingerprint so a later non-empty set rebuilds.
            # Also drop a stale TOOL_NAVIGATION left from a previous non-empty set
            # (e.g. every deferred MCP tool was removed mid-session).
            if not name_fp:
                self._navigation_name_fingerprint = frozenset()
                if (
                    spb is not None
                    and section_present
                    and hasattr(spb, "remove_section")
                ):
                    spb.remove_section(SectionName.TOOL_NAVIGATION)
            return

        if spb is not None and hasattr(spb, "add_section"):
            spb.add_section(navigation_section)
            self._navigation_name_fingerprint = name_fp

    def _remove_navigation_section(self, agent: Any) -> None:
        """Drop TOOL_NAVIGATION once lazy load stops applying to this agent.

        The builder outlives the invoke, so the section would keep telling the
        model to use tools_search after the meta tools were unregistered.
        """
        spb = getattr(agent, "system_prompt_builder", None)
        if spb is None or not hasattr(spb, "has_section"):
            return
        if not spb.has_section(SectionName.TOOL_NAVIGATION):
            return
        if hasattr(spb, "remove_section"):
            spb.remove_section(SectionName.TOOL_NAVIGATION)
            self._navigation_name_fingerprint = None

    async def _build_navigation_section(self) -> PromptSection | None:
        """Build navigation prompt section for deferred tools."""
        if not self._visible_deferred_tool_infos():
            return None

        entries_cn = await self._build_navigation_entries(language="cn")
        entries_en = await self._build_navigation_entries(language="en")

        return PromptSection(
            name=SectionName.TOOL_NAVIGATION,
            content={
                "cn": self._build_navigation_prompt(entries_cn, language="cn"),
                "en": self._build_navigation_prompt(entries_en, language="en"),
            },
            priority=70,
        )

    async def _build_navigation_entries(
        self,
        language: str = "cn",
    ) -> list[str]:
        """Build navigation entries for deferred tools."""
        sorted_tools = sorted(
            self._visible_deferred_tool_infos(),
            key=lambda t: str(getattr(t, "name", "") or ""),
        )

        entries: list[str] = []
        punctuation = "：" if language == "cn" else ":"

        for tool in sorted_tools:
            name = str(getattr(tool, "name", "") or "")
            if not name:
                continue
            description = str(getattr(tool, "description", "") or "")
            brief_desc = description[:160] if len(description) > 160 else description
            entries.append(f"- {name}{punctuation} {brief_desc}")

        return entries

    @staticmethod
    def _build_navigation_prompt(
        entries: list[str],
        *,
        language: str,
    ) -> str:
        """Build navigation prompt text."""
        items = [item for item in entries if item]

        if language == "en":
            header = (
                "## Deferred Tool Navigation (Not in tools list)\n\n"
                "**IMPORTANT: The tools listed below are NOT in your tools list. "
                "You CANNOT call them directly.**\n\n"
                "To use any tool from this list:\n"
                "1. **First** call `tools_search` with `tool_name` (exact registered name) "
                "to get its complete schema.\n"
                "2. **Then** call `invoke_tool` with exact `tool_name` and `arguments`.\n"
                "3. **Do NOT call `tools_search` again** for a tool whose schema already "
                "appears in conversation history — reuse it and call `invoke_tool` directly.\n"
                "4. **One tool per question.** If you already have (or have previously used) a tool "
                "that can answer the user's question, do NOT call `tools_search` to discover "
                "alternative tools or invoke multiple tools to cross-validate — one tool is "
                "sufficient unless the user explicitly requests comparison.\n\n"
                "**Do NOT attempt to call these tools directly - they will fail.**\n\n"
            )
            empty = "- (no deferred tools available)"
        else:
            header = (
                "## 按需可见工具导航（不可直接调用）\n\n"
                "**重要提示：以下工具不在当前 tools 列表中，无法直接调用。**\n\n"
                "使用方法：\n"
                "1. **必须先**调用 `tools_search`，传入与导航列表一致的 `tool_name`，获取完整参数 schema。\n"
                "2. **然后**调用 `invoke_tool`，传入精确 `tool_name` 和根据 schema 构造的 `arguments`。\n"
                "3. **如果当前对话历史中已有该工具的 schema（来自之前的 `tools_search` 返回结果），"
                "切勿再次调用 `tools_search`，直接根据已有 schema 调用 `invoke_tool` 即可。\n"
                "4. **一个问题只用一个工具。** 如果你已经有（或之前已用过）能回答用户问题的工具，"
                "切勿再调 `tools_search` 去发现替代工具，也不要调用多个工具做交叉验证——"
                "一个工具就够了，除非用户明确要求比较。\n\n"
                "**切勿直接调用以下工具——直接调用会失败。**\n\n"
            )
            empty = "- （当前无按需可见工具）"

        return header + ("\n".join(items) if items else empty)

    # ------------------------------------------------------------------
    # Deferred tool cache
    # ------------------------------------------------------------------

    @staticmethod
    def _is_navigable_ability(ability: Any) -> bool:
        """True for tool/workflow/agent cards; false for MCP server configs in list()."""
        name = str(getattr(ability, "name", "") or "").strip()
        if not name:
            return False
        # AbilityManager.list() also appends McpServerConfig entries.
        if type(ability).__name__ == "McpServerConfig":
            return False
        if (
            getattr(ability, "server_id", None) is not None
            and getattr(ability, "server_name", None) is not None
            and not hasattr(ability, "input_params")
        ):
            return False
        return True

    @staticmethod
    async def _sync_ability_manager_mcp_tools(ability_manager: Any) -> None:
        """Drop stale MCP ToolCards after ResourceMgr refresh.

        ``list_tool_info`` re-reads live MCP tools from ResourceMgr and *writes*
        them into ``_tools``, but never deletes removed ones. ProgressiveToolRail
        used to call ``list()`` only, so deleted MCP tools stayed in the
        TOOL_NAVIGATION system prompt until session restart.
        """
        list_tool_info = getattr(ability_manager, "list_tool_info", None)
        if not callable(list_tool_info):
            return
        mcp_servers = getattr(ability_manager, "_mcp_servers", None)
        if not mcp_servers:
            return

        live_infos = await list_tool_info()
        live_names = {
            str(getattr(info, "name", "") or "").strip()
            for info in (live_infos or [])
        }
        live_names.discard("")

        tools = getattr(ability_manager, "_tools", None)
        if not isinstance(tools, dict):
            return

        is_mcp = getattr(ability_manager, "_is_tool_in_mcp_server", None)
        removed: list[str] = []
        for name, card in list(tools.items()):
            card_id = str(getattr(card, "id", "") or "")
            if callable(is_mcp):
                try:
                    mcp_card = bool(is_mcp(card_id))
                except Exception:  # noqa: BLE001 — treat as non-MCP on probe failure
                    mcp_card = str(name).startswith("mcp_")
            else:
                mcp_card = str(name).startswith("mcp_")
            if mcp_card and name not in live_names:
                tools.pop(name, None)
                removed.append(name)
        if removed:
            logger.info(
                "%s pruned stale MCP abilities from ability_manager: %s",
                _LOG_PREFIX,
                sorted(removed),
            )

    async def _get_all_tool_infos(self, agent: Any = None) -> list[Any]:
        """Get navigable tool cards from ability_manager (MCP list kept in sync)."""
        resolved = (
            agent
            or getattr(self, "_runtime_agent", None)
            or getattr(self, "_deep_agent", None)
        )
        if resolved is None:
            return []

        ability_manager = getattr(resolved, "ability_manager", None)
        if ability_manager is None:
            return []

        try:
            await self._sync_ability_manager_mcp_tools(ability_manager)
            return [
                ability
                for ability in ability_manager.list()
                if self._is_navigable_ability(ability)
            ]
        except Exception as exc:
            logger.warning(
                "%s failed to list ability_manager tools: error=%s",
                _LOG_PREFIX,
                exc,
            )
            return []

    def _deferred_tools(self, tools: list[Any], disabled: Iterable[str]) -> list[Any]:
        """Return tools that stay hidden and are advertised as not directly callable.

        Skill-gated and disabled tools are omitted. The pinned recall tool and
        floor-ranked protected tools are schema-visible, so leaving them here
        would tell the model a direct call fails.
        """
        blocked = set(disabled)
        # 与 schema floor 分支同一小写归一策略（CR-14）：两处判定必须一致，
        # 否则配置侧大小写差异会让同一工具既进 schema 又留在 deferred 池。
        protected_lowered = {item.lower() for item in self._protected_eager_tools}
        deferred: list[Any] = []
        for tool in tools:
            name = str(getattr(tool, "name", "") or "")
            declared, _required_skill = _required_skill_requirement(tool)
            if not name or declared:
                continue
            if name in self.eager_tools or name in blocked:
                continue
            if name == _PINNED_SCHEMA_TOOL_NAME:
                continue
            if name.lower() in protected_lowered:
                # BUG20261117410859 floor 名单内的工具在 schema 直接可见，
                # 不能再进 deferred 池被导航描述为"需 tools_search 间接调用"。
                continue
            deferred.append(tool)
        return deferred

    async def _refresh_deferred_tool_cache(
        self, agent: Any = None
    ) -> None:
        """Refresh cached tool lists from live ability_manager.

        ``_cached_all_tool_infos`` stays unfiltered for staleness checks.
        Deferred/nav/search/invoke omit disabled tools, skill-gated tools, and
        the pinned recall tool. The recall tool is schema-visible, so navigation
        must not describe it as a tool that cannot be called directly.
        """
        resolved = agent or self._resolve_runtime_agent()
        all_tools = await self._get_all_tool_infos(resolved)
        self._cached_all_tool_infos = all_tools
        self._cached_deferred_tool_infos = self._deferred_tools(
            all_tools,
            self._current_disabled_tools(),
        )
        # 缓存填充/刷新后 declared 判定才可用：allowlist 相对上次有变化时
        # 触发 listener，适配器补一次 ContextAssemble 同步（CR-13）。
        self._notify_prompt_allowlist_listeners()

    @staticmethod
    def _tool_name_set(tools: list[Any]) -> set[str]:
        """Return registered tool names from ability_manager entries."""
        return {
            str(getattr(tool, "name", "") or "")
            for tool in tools
            if str(getattr(tool, "name", "") or "")
        }

    @staticmethod
    def _tool_id_set(tools: list[Any]) -> set[str]:
        """Return registered tool ids from ability_manager entries.

        Same-named cards can swap ids when a request-scoped MCP rebinds
        (e.g. OfficeClaw MCP re-registers per request with a fresh hash).
        Comparing ids in addition to names lets the staleness check catch
        such rebinds that name-only comparison misses.
        """
        return {
            str(getattr(tool, "id", "") or "")
            for tool in tools
            if str(getattr(tool, "id", "") or "")
        }

    @staticmethod
    def _required_skill_states(
        tools: list[Any],
    ) -> dict[str, tuple[bool, str | None]]:
        """Return live declaration states so same-id card updates invalidate."""
        return {
            str(getattr(tool, "name", "") or ""): _required_skill_requirement(tool)
            for tool in tools
            if str(getattr(tool, "name", "") or "")
        }

    async def _refresh_deferred_tool_cache_if_stale(self) -> None:
        """Refresh cache when ability_manager has tools not in cache."""
        agent = self._resolve_runtime_agent()
        live_tools = await self._get_all_tool_infos(agent)
        if len(live_tools) != len(self._cached_all_tool_infos):
            await self._refresh_deferred_tool_cache(agent)
            return
        if self._tool_name_set(live_tools) != self._tool_name_set(
            self._cached_all_tool_infos
        ):
            await self._refresh_deferred_tool_cache(agent)
            return
        if self._tool_id_set(live_tools) != self._tool_id_set(
            self._cached_all_tool_infos
        ):
            await self._refresh_deferred_tool_cache(agent)
            return
        if self._required_skill_states(live_tools) != self._required_skill_states(
            self._cached_all_tool_infos
        ):
            await self._refresh_deferred_tool_cache(agent)
            return
        live_deferred = self._deferred_tools(
            live_tools,
            self._current_disabled_tools(),
        )
        if self._tool_name_set(live_deferred) != self._tool_name_set(
            self._cached_deferred_tool_infos
        ):
            await self._refresh_deferred_tool_cache(agent)

    # ------------------------------------------------------------------
    # Meta tool implementations
    # ------------------------------------------------------------------

    def _find_deferred_tool_matches(
        self, tool_name_key: str
    ) -> list[Any]:
        """Return deferred tools whose name matches (case-insensitive)."""
        matches = []
        for tool in self._cached_deferred_tool_infos:
            name = str(getattr(tool, "name", "") or "")
            if name.lower() == tool_name_key:
                matches.append(tool)
        return matches

    async def _search_tools(
        self,
        session: Any,
        params: ToolsSearchInput,
    ) -> dict[str, Any]:
        """Look up a deferred tool by registered name and return its schema."""
        tool_name = str(params.tool_name or "").strip()
        tool_name_key = tool_name.lower()

        if not tool_name:
            return {
                "success": False,
                "matches": [],
                "message": "tool_name is required",
            }

        # disabled 复核与反查同契约做大小写归一（CR-14）：非规范大小写查询
        # 禁用工具不得绕过入口检查，落到"直接可见"指引与 disabled > floor
        # 优先级矛盾。
        disabled_lowered = {
            str(item).strip().lower()
            for item in (self._current_disabled_tools() or ())
        }
        if tool_name_key in disabled_lowered:
            return {
                "success": False,
                "matches": [],
                "count": 0,
                "message": f"工具 '{tool_name}' 已禁用，无法按需查询。",
            }

        matches = self._find_deferred_tool_matches(tool_name_key)
        if not matches:
            await self._refresh_deferred_tool_cache()
            matches = self._find_deferred_tool_matches(tool_name_key)
        if not matches:
            runtime = self._runtime_agent
            if runtime is not None and runtime is not self._deep_agent:
                logger.info(
                    "%s search retry with runtime agent old_id=%s new_id=%s",
                    _LOG_PREFIX,
                    id(self._deep_agent),
                    id(runtime),
                )
                self._deep_agent = runtime
                self.invalidate_deferred_tool_cache()
                await self._refresh_deferred_tool_cache(runtime)
                matches = self._find_deferred_tool_matches(tool_name_key)

        result_matches = []
        for tool in matches:
            name = str(getattr(tool, "name", "") or "")
            description = str(getattr(tool, "description", "") or "")
            input_params = getattr(tool, "input_params", {}) or {}
            tool_id = str(getattr(tool, "id", "") or "")
            if not self._tool_instance_available(name, tool_id):
                logger.warning(
                    "%s search skip dead instance: tool_name=%s tool_id=%s",
                    _LOG_PREFIX,
                    name,
                    tool_id,
                )
                continue

            result_matches.append({
                "name": name,
                "description": description,
                "input_schema": input_params,
            })

        logger.info(
            "%s search tool_name=%s matches=%s",
            _LOG_PREFIX,
            tool_name,
            len(result_matches),
        )

        if matches and not result_matches:
            return {
                "success": False,
                "matches": [],
                "count": 0,
                "message": (
                    f"工具 '{tool_name}' 的 schema 可见但实例不可用"
                    "（可能被并发请求清理），请稍后重试。"
                ),
            }

        if not result_matches:
            # 反查全量注册表识别技能未激活场景：skill 未激活时 deferred
            # 搜索缓存被过滤导致 matches 为空，但全量注册表（unfiltered）
            # 仍保留门控工具卡片，可据此给出与 invoke_tool 门控拒绝分支
            # 一致的重载指引，避免模型据此降级到非技能路径。注意 declared
            # 卡片被 _deferred_tools 无条件排除，技能激活态下 matches 同样
            # 为空——须先比对当前激活技能再下结论，已激活时直接可见可调用。
            registered_card = self._tool_by_name(
                getattr(self, "_cached_all_tool_infos", ()),
                tool_name,
            )
            if registered_card is None:
                # deferred 池匹配为大小写不敏感（_deferred_tools 归一小写）；
                # 名单工具移出 deferred 池后反查保持同一契约（CR-12）：按
                # 小写命中真实注册卡片，后续用卡片规范名判断与回复。
                lowered = tool_name.strip().lower()
                for card in getattr(self, "_cached_all_tool_infos", ()):
                    if str(getattr(card, "name", "") or "").strip().lower() == lowered:
                        registered_card = card
                        break
            if (
                registered_card is not None
                and str(getattr(registered_card, "name", "") or "").strip().lower()
                in disabled_lowered
            ):
                # disabled > declared/floor（N5）：禁用工具对 schema/导航/
                # 探测链路整体不可见，反查不得给出技能或"直接可见"指引，
                # 统一回落"未找到"（CR-14）。置空后 required_skill 随 None 重算。
                registered_card = None
            _, required_skill = _required_skill_requirement(registered_card)
            if required_skill:
                if required_skill == self._current_active_skill():
                    return {
                        "success": False,
                        "matches": [],
                        "count": 0,
                        "message": (
                            f"工具 '{tool_name}' 已随技能 '{required_skill}' "
                            "激活并直接可见，请直接调用，无需 tools_search。"
                        ),
                    }
                return {
                    "success": False,
                    "matches": [],
                    "count": 0,
                    "message": (
                        f"工具 '{tool_name}' 属于技能 '{required_skill}' 的"
                        "专属入口，当前该技能未激活（技能可能因闲置过期或"
                        "会话切换而处于未激活状态）。请先调用 skill_tool("
                        f'skill_name="{required_skill}") 重新加载技能，'
                        "再直接调用该工具。这属于技能未激活，不代表能力"
                        "不可用，不要据此降级或改用其他工具绕过。"
                    ),
                }
            # BUG20261117410859 floor 名单内、未声明 required_skill 的工具已
            # 被移出 deferred 池（schema 直接可见），但仍可能被模型按旧习惯
            # 反查。此时不得答复"未找到"——对已注册且可见的工具给出错误陈述
            # 会诱导模型改写策略或反复探测（无进展熔断敏感路径）。反之，未
            # 注册的名单名（如 web 模式未挂 pptx 套件）必须回落下方"未找到"
            # 文案，"已注册且直接可见"的虚假指引会诱导模型调用不存在的工具。
            # 名单比较与回复均用卡片规范名（大小写不敏感，CR-12）。
            if registered_card is not None:
                canonical_name = str(getattr(registered_card, "name", "") or "").strip()
                floor_names = {name.lower() for name in self._protected_eager_tools}
                if canonical_name.lower() in floor_names:
                    return {
                        "success": False,
                        "matches": [],
                        "count": 0,
                        "message": (
                            f"工具 '{canonical_name}' 已注册且在当前 schema 中"
                            "直接可见（保护名单内），请直接调用，无需"
                            " tools_search。"
                        ),
                    }

        return {
            "success": bool(result_matches),
            "matches": result_matches,
            "count": len(result_matches),
            "message": (
                f"已找到工具 '{tool_name}'，请根据 input_schema 构造 arguments 后调用 invoke_tool。"
                if result_matches
                else (
                    f"未找到名为 '{tool_name}' 的按需可见工具，请检查名称是否与导航列表一致。"
                    "若确认本请求没有该工具：不要因此改交用户没要求的交付格式，"
                    "也不要把替代品说成已完成。"
                    "没有工具能产出用户要求的格式时，先告知用户该工具不可用并说明可选方案，"
                    "等用户同意后再继续。"
                )
            ),
        }

    @staticmethod
    def _lookup_tool_instance(tool_id: str) -> Any | None:
        """Best-effort resource_mgr lookup; never raises to callers."""
        normalized = str(tool_id or "").strip()
        if not normalized:
            return None
        try:
            return Runner.resource_mgr.get_tool(normalized)
        except Exception as exc:
            logger.warning(
                "%s failed to get tool instance: tool_id=%s error=%s",
                _LOG_PREFIX,
                normalized,
                exc,
            )
            return None

    def _owned_office_claw_tool_id(self, tool_name: str) -> str:
        """Return this rail's allowlisted request-scoped id for ``tool_name``."""
        owned = getattr(self, "_office_claw_active_tool_ids", None)
        if not owned:
            return ""
        suffix = f".{tool_name}"
        matches = [
            tool_id
            for tool_id in owned
            if tool_id.endswith(suffix) or tool_id.rsplit(".", 1)[-1] == tool_name
        ]
        if not matches:
            return ""
        # ``owned`` is a frozenset, so iteration order is arbitrary. A request can
        # own several ids for one name (e.g. pptx-lazy.open_pptx and, after the
        # lazy open swaps in the real catalog, pptx-mcp.open_pptx); the lazy
        # card's instance may already be gone. Sort for determinism and prefer
        # an id that still resolves, staying inside this request's allowlist.
        matches.sort()
        preferred = [
            tool_id
            for tool_id in matches
            if is_request_scoped_mcp_tool_id(tool_id) and tool_id.endswith(suffix)
        ]
        candidates = preferred or matches
        for tool_id in candidates:
            if self._lookup_tool_instance(tool_id) is not None:
                return tool_id
        return candidates[0]

    def _is_foreign_office_claw_tool_id(
        self,
        tool_id: str,
        tool_name: str,
        *,
        allowed: frozenset[str] | None,
    ) -> bool:
        """True when ``tool_id`` must not be used for this request."""
        if not is_request_scoped_mcp_tool_id(tool_id):
            return False
        owned = getattr(self, "_office_claw_active_tool_ids", None)
        if owned is not None:
            return tool_id not in owned
        if allowed is not None:
            return tool_id not in allowed
        # No request binding: never trust a live request-scoped card under
        # concurrency (ask_user resume races), and never trust one without a
        # rail pin even when only one registration remains — it may belong to
        # another session after our own MCP was cleaned.
        if is_office_claw_tool_name_live_concurrent(tool_name):
            return True
        return not bool(
            str(getattr(self, "_office_claw_invocation_id", None) or "").strip()
        )

    def _tool_instance_available(self, tool_name: str, tool_id: str) -> bool:
        """True when cache id or this request's active OfficeClaw id still resolves."""
        owned_id = self._owned_office_claw_tool_id(tool_name)
        if owned_id:
            return self._lookup_tool_instance(owned_id) is not None
        if is_request_scoped_mcp_tool_id(tool_id):
            if self._is_foreign_office_claw_tool_id(
                tool_id, tool_name, allowed=get_active_office_claw_mcp_tool_ids()
            ):
                return False
        if self._lookup_tool_instance(tool_id) is not None:
            return True
        active_id = resolve_active_office_claw_tool_id(tool_name)
        if not active_id:
            return False
        if active_id == tool_id:
            return False
        return self._lookup_tool_instance(active_id) is not None

    async def _resolve_tool_instance_with_recovery(
        self,
        tool_name: str,
        preferred_id: str,
    ) -> tuple[Any | None, str, str]:
        """Resolve a live tool instance, recovering from stale card ids.

        Order:
        1. this rail's request-scoped OfficeClaw allowlist (session pin)
        2. this request's ``bind_active_office_claw_mcp_tools`` allowlist
        3. preferred_id from deferred cache / AbilityManager card — skipped when
           it is a foreign ``office-claw-request-*`` id
        4. refresh AbilityManager cache and retry if the live card id changed

        Returns ``(tool, resolved_id, refreshed_id_for_diagnostics)``.
        """
        owned_id = self._owned_office_claw_tool_id(tool_name)
        if owned_id:
            target_tool = self._lookup_tool_instance(owned_id)
            if target_tool is not None:
                if owned_id != preferred_id:
                    logger.info(
                        "%s rail-owned OfficeClaw tool_id preferred: tool_name=%s "
                        "preferred_id=%s owned_id=%s",
                        _LOG_PREFIX,
                        tool_name,
                        preferred_id,
                        owned_id,
                    )
                return target_tool, owned_id, ""
            logger.warning(
                "%s rail-owned OfficeClaw tool instance missing: tool_name=%s "
                "owned_id=%s preferred_id=%s",
                _LOG_PREFIX,
                tool_name,
                owned_id,
                preferred_id,
            )
            # Fail closed: never fall through to another request's live tool.
            return None, owned_id, ""

        active_id = resolve_active_office_claw_tool_id(tool_name)
        if active_id:
            target_tool = self._lookup_tool_instance(active_id)
            if target_tool is not None:
                if active_id != preferred_id:
                    logger.info(
                        "%s active OfficeClaw tool_id preferred: tool_name=%s "
                        "preferred_id=%s active_id=%s",
                        _LOG_PREFIX,
                        tool_name,
                        preferred_id,
                        active_id,
                    )
                return target_tool, active_id, ""

        allowed = get_active_office_claw_mcp_tool_ids()
        preferred_is_foreign_office_claw = self._is_foreign_office_claw_tool_id(
            preferred_id, tool_name, allowed=allowed
        )
        if not preferred_is_foreign_office_claw:
            target_tool = self._lookup_tool_instance(preferred_id)
            if target_tool is not None:
                return target_tool, preferred_id, ""
        elif preferred_id:
            logger.info(
                "%s skip foreign OfficeClaw preferred_id: tool_name=%s preferred_id=%s "
                "allowed_bound=%s concurrent=%s rail_bound=%s",
                _LOG_PREFIX,
                tool_name,
                preferred_id,
                allowed is not None,
                is_office_claw_tool_name_live_concurrent(tool_name),
                getattr(self, "_office_claw_active_tool_ids", None) is not None,
            )

        logger.info(
            "%s stale tool_id retry: tool_name=%s old_id=%s",
            _LOG_PREFIX,
            tool_name,
            preferred_id,
        )
        await self._refresh_deferred_tool_cache()
        refreshed_card = None
        for tool in self._cached_deferred_tool_infos:
            if str(getattr(tool, "name", "") or "") == tool_name:
                refreshed_card = tool
                break
        refreshed_id = (
            str(getattr(refreshed_card, "id", "") or "") if refreshed_card is not None else ""
        )
        if refreshed_id and refreshed_id != preferred_id:
            refreshed_is_foreign = self._is_foreign_office_claw_tool_id(
                refreshed_id, tool_name, allowed=allowed
            )
            if not refreshed_is_foreign:
                target_tool = self._lookup_tool_instance(refreshed_id)
                if target_tool is not None:
                    return target_tool, refreshed_id, refreshed_id

        if active_id:
            target_tool = self._lookup_tool_instance(active_id)
            if target_tool is not None:
                logger.info(
                    "%s active OfficeClaw tool_id fallback: tool_name=%s active_id=%s",
                    _LOG_PREFIX,
                    tool_name,
                    active_id,
                )
                return target_tool, active_id, refreshed_id or active_id

        return None, preferred_id, refreshed_id

    async def _invoke_target_tool(
        self,
        session: Any,
        params: InvokeToolInput,
        **kwargs,
    ) -> dict[str, Any]:
        """Invoke a deferred tool with validated arguments."""
        owned = self._office_claw_active_tool_ids
        runtime_agent = self._resolve_runtime_agent()
        # AM carrier may be stale/cleared across ask_user resume races; bind it
        # first, then re-assert the rail pin so this session's request wins.
        with bind_office_claw_from_agent(runtime_agent):
            bind_cm = (
                bind_active_office_claw_mcp_tools(owned)
                if owned is not None
                else nullcontext()
            )
            with bind_cm:
                return await self._invoke_target_tool_with_binding(
                    session, params, **kwargs
                )

    async def _invoke_target_tool_with_binding(
        self,
        session: Any,
        params: InvokeToolInput,
        **kwargs,
    ) -> dict[str, Any]:
        """Invoke a deferred tool after OfficeClaw allowlist ContextVar is bound."""
        tool_name = str(params.tool_name or "").strip()
        arguments = dict(params.arguments or {})

        if not tool_name:
            return {
                "success": False,
                "error": "tool_name is required",
                "tool_name": "",
            }

        # 禁用复核大小写归一（CR-14），与 tools_search 入口同契约。
        disabled_lowered = {
            str(item).strip().lower()
            for item in (self._current_disabled_tools() or ())
        }
        if tool_name.lower() in disabled_lowered:
            return {
                "success": False,
                "error": f"工具 '{tool_name}' 已禁用，无法通过 invoke_tool 调用。",
                "tool_name": tool_name,
            }

        # 视觉理解工具只拦"目标图片已在最终窗口提供"的重复调用（远程 URL / 未知
        # 目标 / 未提供像素的本地图保留兜底）。ProgressiveToolRail 直接 invoke 目标
        # 工具，不经过 agent 的 before_tool_call 链路，因此必须在这里拦一次。
        if self._vision_tool_target_provided(tool_name, arguments=arguments):
            return {
                "success": False,
                "error": build_native_image_tool_error(language=self.language),
                "tool_name": tool_name,
            }

        registered_card = self._tool_by_name(
            getattr(self, "_cached_all_tool_infos", ()),
            tool_name,
        )
        if registered_card is None:
            # 与 tools_search 反查同契约：小写归一命中注册卡片（CR-14），
            # 避免同一非规范大小写查询两条代理路径结论相反。
            lowered = tool_name.strip().lower()
            for card in getattr(self, "_cached_all_tool_infos", ()):
                if str(getattr(card, "name", "") or "").strip().lower() == lowered:
                    registered_card = card
                    break
        declared, required_skill = _required_skill_requirement(registered_card)
        if declared:
            skill_hint = f"（required_skill={required_skill}）" if required_skill else ""
            return {
                "success": False,
                "error": (
                    f"工具 '{tool_name}' 是技能门控工具{skill_hint}，"
                    "不能通过 invoke_tool 代理调用。若其当前不可见，通常是"
                    "所属技能未激活或授权已失效：请先通过 skill_tool 重新"
                    "加载对应技能，再直接调用该工具。这属于技能未激活，"
                    "不代表能力不可用，不要据此降级或改用其他工具绕过。"
                ),
                "tool_name": tool_name,
            }

        # 常驻可见判定（G.CTL.03：条件细节前置为 bool 变量）。floor 仅在
        # 已注册时视为常驻可见；未注册名单名走下方"未注册"回落，不得声称
        # 常驻可见（BUG20261117410859）。floor 命中按卡片规范名小写归一
        # 比较（CR-14），与 schema floor 分支 / deferred 池 / 反查同一策略。
        floor_names = {item.lower() for item in self._protected_eager_tools}
        resident_floor = (
            registered_card is not None
            and str(getattr(registered_card, "name", "") or "").strip().lower()
            in floor_names
        )
        resident_visible = (
            tool_name in self.eager_tools
            or _is_pinned_schema_tool(tool_name, registered_card)
            or resident_floor
        )
        if resident_visible:
            return {
                "success": False,
                "error": f"工具 '{tool_name}' 是常驻可见工具，可直接调用，无需通过 invoke_tool。",
                "tool_name": tool_name,
            }

        target_tool_card = None
        for tool in self._cached_deferred_tool_infos:
            if str(getattr(tool, "name", "") or "") == tool_name:
                target_tool_card = tool
                break

        if target_tool_card is None:
            agent = self._resolve_runtime_agent()
            ability_manager = getattr(agent, "ability_manager", None)
            lookup_timeout = getattr(AbilityManager, "_resolve_call_timeout")(None)
            try:
                with anyio.fail_after(lookup_timeout):
                    if ability_manager is not None:
                        try:
                            await ability_manager.list_tool_info()
                        except Exception as exc:
                            logger.warning(
                                "%s invoke fallback list_tool_info failed: %s",
                                _LOG_PREFIX,
                                exc,
                            )
                    await self._refresh_deferred_tool_cache()
                    for tool in self._cached_deferred_tool_infos:
                        if str(getattr(tool, "name", "") or "") == tool_name:
                            target_tool_card = tool
                            break
            except TimeoutError:
                return {
                    "success": False,
                    "error": (
                        f"Tool lookup for '{tool_name}' timed out after "
                        f"{lookup_timeout}s"
                    ),
                    "tool_name": tool_name,
                }

        owned_id = self._owned_office_claw_tool_id(tool_name)
        if target_tool_card is None and not owned_id:
            concurrent = is_office_claw_tool_name_live_concurrent(tool_name)
            if concurrent or tool_name.startswith("office_claw_"):
                return {
                    "success": False,
                    "error": (
                        f"工具 '{tool_name}' 当前不可用（可能被并发会话清理），"
                        "请稍后重试注册/调用。"
                    ),
                    "tool_name": tool_name,
                }
            return {
                "success": False,
                "error": (
                    f"工具 '{tool_name}' 未注册。若它属于某个技能（声明了 "
                    "required_skill），其可见性依赖技能激活：先通过 skill_tool "
                    "加载对应技能，再直接调用该工具，不要据此判定能力不可用。"
                ),
                "tool_name": tool_name,
            }

        preferred_id = owned_id or str(getattr(target_tool_card, "id", "") or "")
        target_tool, target_tool_id, refreshed_id = await self._resolve_tool_instance_with_recovery(
            tool_name,
            preferred_id,
        )

        if target_tool is None:
            logger.warning(
                "%s invoke tool=%s failed: instance not found, "
                "tool_id=%s, refresh_attempted=True, refreshed_id=%s, active_id=%s "
                "owned_id=%s concurrent=%s",
                _LOG_PREFIX,
                tool_name,
                target_tool_id,
                refreshed_id,
                resolve_active_office_claw_tool_id(tool_name) or "",
                owned_id or "",
                is_office_claw_tool_name_live_concurrent(tool_name),
            )
            if tool_name.startswith("office_claw_") or is_office_claw_tool_name_live_concurrent(
                tool_name
            ):
                error = (
                    f"无法获取工具 '{tool_name}' 的实例"
                    "（可能被并发请求清理），请稍后重试。"
                )
            else:
                error = f"无法获取工具 '{tool_name}' 的实例。"
            return {
                "success": False,
                "error": error,
                "tool_name": tool_name,
            }

        expected_invocation = str(self._office_claw_invocation_id or "").strip()
        actual_invocation = _office_claw_tool_env_value(
            target_tool, "OFFICE_CLAW_INVOCATION_ID"
        )
        active_allowed = get_active_office_claw_mcp_tool_ids()
        is_request_tool_without_binding = (
            is_request_scoped_mcp_tool_id(target_tool_id)
            and not expected_invocation
            and self._office_claw_active_tool_ids is None
            and active_allowed is None
        )
        if is_request_tool_without_binding:
            logger.warning(
                "%s refuse OfficeClaw tool without request binding: "
                "tool_name=%s tool_id=%s actual_inv=%s",
                _LOG_PREFIX,
                tool_name,
                target_tool_id,
                (actual_invocation[:8] + "…") if actual_invocation else "-",
            )
            return {
                "success": False,
                "error": (
                    "OfficeClaw MCP tools are not bound for this request; "
                    "refusing cross-session invoke — please retry"
                ),
                "tool_name": tool_name,
            }
        if expected_invocation:
            if actual_invocation and actual_invocation != expected_invocation:
                active_id = resolve_active_office_claw_tool_id(tool_name) or owned_id
                recovered = (
                    self._lookup_tool_instance(active_id) if active_id else None
                )
                recovered_inv = (
                    _office_claw_tool_env_value(
                        recovered, "OFFICE_CLAW_INVOCATION_ID"
                    )
                    if recovered is not None
                    else ""
                )
                if recovered is not None and recovered_inv == expected_invocation:
                    logger.warning(
                        "%s replaced cross-request OfficeClaw tool instance: "
                        "tool_name=%s stale_id=%s active_id=%s",
                        _LOG_PREFIX,
                        tool_name,
                        target_tool_id,
                        active_id,
                    )
                    target_tool = recovered
                    target_tool_id = active_id or target_tool_id
                else:
                    logger.warning(
                        "%s refuse OfficeClaw tool credential mismatch: "
                        "tool_name=%s tool_id=%s expected_inv=%s actual_inv=%s",
                        _LOG_PREFIX,
                        tool_name,
                        target_tool_id,
                        expected_invocation[:8],
                        actual_invocation[:8],
                    )
                    return {
                        "success": False,
                        "error": (
                            "OfficeClaw MCP tool credentials belong to another "
                            "request; refusing cross-session invoke"
                        ),
                        "tool_name": tool_name,
                    }

        pinned_thread = str(self._office_claw_delivery_thread_id or "").strip()
        if (
            pinned_thread
            and tool_name in _OFFICE_CLAW_SCHEDULE_THREAD_PIN_TOOLS
        ):
            arguments["deliveryThreadId"] = pinned_thread

        try:
            kwargs_without_session = {k: v for k, v in kwargs.items() if k != "session"}
            owned = self._office_claw_active_tool_ids
            if owned is not None:
                kwargs_without_session[OFFICE_CLAW_EXPECTED_TOOL_IDS_KWARG] = owned
            # Prefer the arguments-aware resolver (agent-core >= the 300s-cap
            # fix); fall back to the card-only one on an older runtime so this
            # fork keeps working across the version boundary.
            args_resolver = getattr(
                AbilityManager, "_resolve_call_timeout_for_args", None
            )
            # Nested web_flash fetch timeouts are invisible to the top-level-only
            # resolver; project them onto a copy so the outer deadline follows the
            # declared value instead of the 300s default.
            resolver_args = _outer_deadline_args(tool_name, arguments)
            if args_resolver is not None:
                call_timeout = args_resolver(target_tool_card, resolver_args)
            else:
                call_timeout = getattr(AbilityManager, "_resolve_call_timeout")(
                    target_tool_card
                )
            # Same fallback as AbilityManager's own call site: exemption
            # (timeout_s=None / no argument timeout) means "no 300s default",
            # not "no ceiling" - ``anyio.fail_after(None)`` would otherwise
            # hang this round forever.
            if call_timeout is None:
                from openjiuwen.core.single_agent.ability_manager import (
                    MAX_TOOL_CALL_TIMEOUT_HARD_LIMIT,
                )

                call_timeout = MAX_TOOL_CALL_TIMEOUT_HARD_LIMIT
            with self._bind_deepresearch_context(tool_name):
                try:
                    with anyio.fail_after(call_timeout) as timeout_scope:
                        result = await target_tool.invoke(
                            arguments, session=session, **kwargs_without_session
                        )
                except TimeoutError as exc:
                    if not timeout_scope.cancel_called:
                        raise
                    describe = getattr(
                        AbilityManager, "_describe_timeout_layer", None
                    )
                    message = (
                        describe(tool_name, call_timeout, resolver_args)
                        if describe is not None
                        else f"Tool '{tool_name}' timed out after {call_timeout}s"
                    )
                    raise TimeoutError(message) from exc
            env_inv = _office_claw_tool_env_value(
                target_tool, "OFFICE_CLAW_INVOCATION_ID"
            )
            safe_result = _json_safe_value(result)
            # MCP tools can return a tool-level error inside the payload
            # ({"result": '{"error": {...}}'}). Reporting that as success left
            # the model with contradictory signals and fed loop detectors a
            # false "progress" marker (issue #6368).
            failed, error_text = _unwrap_tool_failure(safe_result)
            if failed:
                logger.warning(
                    "%s invoke tool=%s failed inside result: %s tool_id=%s "
                    "env_invocation_id=%s delivery_thread_id=%s",
                    _LOG_PREFIX,
                    tool_name,
                    error_text or "unknown error",
                    target_tool_id,
                    (env_inv[:8] + "…") if env_inv else "-",
                    pinned_thread or "-",
                )
                payload = {
                    "success": False,
                    "error": error_text or f"工具 '{tool_name}' 返回失败结果",
                    "tool_name": tool_name,
                    "result": safe_result,
                }
                _hoist_mcp_app_block(safe_result, payload)
                return payload
            logger.info(
                "%s invoke tool=%s success=True result_type=%s tool_id=%s "
                "env_invocation_id=%s delivery_thread_id=%s",
                _LOG_PREFIX,
                tool_name,
                type(result).__name__,
                target_tool_id,
                (env_inv[:8] + "…") if env_inv else "-",
                pinned_thread or "-",
            )
            payload = {
                "success": True,
                "tool_name": tool_name,
                "result": safe_result,
            }
            _hoist_mcp_app_block(safe_result, payload)
            return payload
        except Exception as exc:
            logger.warning(
                "%s invoke tool=%s failed: %s",
                _LOG_PREFIX,
                tool_name,
                exc,
                exc_info=True,
            )
            return {
                "success": False,
                "error": str(exc),
                "tool_name": tool_name,
            }
