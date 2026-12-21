# Copyright (c) Huawei Technologies Co., Ltd. 2025. All rights reserved.

"""CircuitBreakerRail - Agent 循环检测断路器.

检测类型:
  - generic_repeat:      相同工具+参数重复 (WARNING≥10)
  - unknown_tool_repeat: 错误工具连续调用 (CRITICAL≥10)
  - global_breaker:      工具无进展兜底中断 (CRITICAL≥30)
  - ping_pong:           两工具交替循环，尾部无进展轮次 (WARNING≥10, CRITICAL≥20)
  - non_retryable_tool:  同一工具+参数连续返回非重试契约 (CRITICAL≥3)

部署边界:
  本 rail 仅在 ``execution_guard.circuit_breaker.enabled: true`` 时挂载；
  默认部署使用 agent_ras 的 repeat_tool 检测链，不消费
  ``tool_result_contract``，因此默认不会触发 non_retryable_tool。
"""

from __future__ import annotations

import asyncio
import contextvars
import hashlib
import json
import re
import time
from dataclasses import dataclass
from typing import Any

from openjiuwen.core.single_agent.rail.base import AgentCallbackContext, InvokeInputs
from openjiuwen.harness.agent_ras.window import stable_result_hash
from openjiuwen.harness.rails.base import DeepAgentRail

from jiuwenswarm.agents.harness.common.tool_result_schema import (
    _envelope_structural_failure,
    _is_failure_error_value,
    _nested_business_failure,
    is_legacy_text_failure,
)
from jiuwenswarm.agents.harness.common.tools.tool_result_contract import (
    is_non_retryable_tool_result,
)
from jiuwenswarm.common.utils import logger


@dataclass
class CircuitBreakerConfig:
    warning_threshold: int = 10
    critical_threshold: int = 20
    global_breaker_threshold: int = 30
    unknown_tool_threshold: int = 10
    non_retryable_threshold: int = 3

    @property
    def history_size(self) -> int:
        return max(
            4 * self.critical_threshold,
            2 * self.global_breaker_threshold,
            2 * self.unknown_tool_threshold,
            2 * self.non_retryable_threshold,
        )

_invoke_sid: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "circuit_breaker_invoke_sid",
    default=None,
)

# 工具信封常用 "none" 表示"无此字段"，与 None 一样不算业务正文。
_EMPTY_TEXT_PLACEHOLDERS = frozenset({"none"})


def _business_text(value: Any) -> str:
    """Canonical business text for a top-level result key.

    ``None`` and the ``"none"`` placeholder count as absent: JSON tool
    envelopes commonly carry ``content: null`` / ``error: null``, and
    ``str(None)`` would otherwise look like real text and skip the payload
    fallback.
    """
    if value is None:
        return ""
    text = value if isinstance(value, str) else str(value)
    text = text.strip()
    return "" if text.lower() in _EMPTY_TEXT_PLACEHOLDERS else text

# 报错文案按语言 × 检测器分表，占位符 {tool_name} / {count} 在渲染时填充。
# 语言键与 openjiuwen SUPPORTED_LANGUAGES 对齐：("cn", "en")。
_MESSAGES: dict[str, dict[str, str]] = {
    "cn": {
        "global_circuit_breaker": "全局断路器: {tool_name} 连续 {count} 次无进展",
        "unknown_tool_repeat": "未知工具 {tool_name} 连续调用 {count} 次，停止重试",
        "ping_pong_critical": "Ping-Pong 循环: {count} 轮交替无进展，阻断",
        "ping_pong_warning": "Ping-Pong 警告: {count} 轮交替无进展",
        "generic_repeat": "工具 {tool_name} 已重复调用 {count} 次，请检查是否有效",
        "non_retryable_tool": "工具 {tool_name} 的前置条件不满足且已被要求停止重试，现已终止本轮",
    },
    "en": {
        "global_circuit_breaker": (
            "Circuit breaker: {tool_name} made no progress for {count} consecutive calls"
        ),
        "unknown_tool_repeat": (
            "Unknown tool {tool_name} called {count} times in a row, stopping retries"
        ),
        "ping_pong_critical": (
            "Ping-pong loop: {count} alternating calls with no progress, blocked"
        ),
        "ping_pong_warning": "Ping-pong warning: {count} alternating calls with no progress",
        "generic_repeat": (
            "Tool {tool_name} has been repeated {count} times, please verify it is effective"
        ),
        "non_retryable_tool": (
            "Tool {tool_name} reported a non-retryable precondition failure {count} times; "
            "the current turn is being stopped"
        ),
    },
}

_DEFAULT_LANGUAGE = "cn"

# 按工具排除不影响执行语义的顶层 metadata 键（不参与 args_hash）。
_METADATA_ONLY_TOP_LEVEL: dict[str, frozenset[str]] = {
    "bash": frozenset({"description"}),
    "powershell": frozenset({"description"}),
    "Agent": frozenset({"description"}),
}

__all__ = [
    "CircuitBreakerConfig",
    "CircuitBreakerRail",
    "ToolResultErrorDetector",
    "ToolCallRecord",
    "DetectionResult",
    "PingPongResult",
]


def _normalize_language(language: str | None) -> str:
    """归一语言键：config 用 zh，rail 内部用 cn；非法值回落默认。"""
    lang = (language or "").strip().lower()
    if lang == "zh":
        lang = "cn"
    return lang if lang in _MESSAGES else _DEFAULT_LANGUAGE


class ToolResultErrorDetector:
    """从工具返回结果的结构化字段推断是否发生错误。

    支持 ToolOutput / dict / JSON 字符串 / repr 字符串归一化后判定。
    当前与 CircuitBreakerRail 同文件维护；其他模块可直接 import 复用::

        from jiuwenswarm.agents.harness.common.rails.execution_guard.circuit_breaker_rail import (
            ToolResultErrorDetector,
        )
    """

    _ERROR_STATUSES = frozenset({"error", "failed", "failure"})
    _EXIT_KEYS = ("exit_code", "exitCode", "returncode", "return_code")
    _REPR_SUCCESS_FALSE = re.compile(r"^success\s*=\s*False\b", re.IGNORECASE)
    _REPR_SUCCESS_TRUE = re.compile(r"^success\s*=\s*True\b", re.IGNORECASE)

    # 裸字符串失败标记：部分工具无法通过结构化 success 字段表达失败，只能在
    # 没有产出结构化结果的路径上返回纯文本。只有当某个前缀是失败结果独有、
    # 成功输出绝不会以其开头时才能加入（契约见
    # tests/unit_tests/agentserver/rails/test_tool_result_error_detector.py）。
    #
    # ``[ERROR]:`` 是项目内工具失败的通用约定（见
    # jiuwenswarm/agents/harness/common/tools/ 下的 search / image / audio /
    # video / pdf / web_fetch 等模块）。这些工具成功时本就返回纯文本 —— 结果
    # 列表、转写、模型回答 —— 失败时没有结构化字段可用，只能靠该前缀表达。
    #
    # 功能特定的标记不应写死在这个通用探测器里 —— 类文档已声明它可被其他模块
    # 直接复用，而各调用方对误判/漏判的容忍度并不相同，一个错误的前缀会同时
    # 影响所有调用方。功能模块改用 register_plain_error_prefix 注册自己的
    # 标记，无需改动本文件。
    _PLAIN_ERROR_PREFIXES = ("[ERROR]:",)
    _extra_plain_error_prefixes: set[str] = set()

    @classmethod
    def register_plain_error_prefix(cls, prefix: str) -> None:
        """为"失败即裸字符串"的工具注册一个专属前缀，无需改动本文件。

        前缀必须是失败结果独有的标记，成功输出绝不会以其开头，否则会把成功
        结果误判为失败。匹配大小写不敏感。
        """
        marker = prefix.strip().upper()
        if marker:
            cls._extra_plain_error_prefixes.add(marker)

    @classmethod
    def _plain_error_prefixes(cls) -> tuple[str, ...]:
        return cls._PLAIN_ERROR_PREFIXES + tuple(cls._extra_plain_error_prefixes)

    @staticmethod
    def has_error(value: Any) -> bool:
        """结构化字段或业务拒绝态明确指示错误时返回 True，否则返回 False。"""
        payload = ToolResultErrorDetector._normalize(value)
        if payload is None:
            # 只认权限 / 参数等失败独有前缀；``Error:`` 散文仍按本类原契约不匹配。
            return is_legacy_text_failure(value)
        if ToolResultErrorDetector._dict_has_error(payload):
            return True
        # 单独出现的 error / error_message 与归一器的矛盾判定同面；不放进
        # _dict_has_error，保持它与 has_failure_signal 的逐字同源约束。
        if _is_failure_error_value(payload.get("error_message")):
            return True
        if _is_failure_error_value(payload.get("error")):
            return True
        # data 层单独的错误文案同样是失败；不把 data.status=rejected 等业务
        # 字段算进来，避免误伤查询结果。
        data = payload.get("data")
        if isinstance(data, dict) and _is_failure_error_value(data.get("error_message")):
            return True
        # result / raw_output 信封里的结构化失败同样不是成功；data 由
        # _dict_has_error 负责，两层都复用归一器的同一判定。
        if _envelope_structural_failure(payload)[0]:
            return True
        # 业务拒绝（applied=false / status=rejected / failures 非空）不是成功。
        # 用归一器同源的嵌套下探，覆盖 result / data 信封，避免两侧判定分叉。
        return _nested_business_failure(payload)[0]

    @staticmethod
    def has_explicit_success(value: Any) -> bool:
        """结构化字段明确指示成功时返回 True，否则返回 False。"""
        payload = ToolResultErrorDetector._normalize(value)
        if payload is None or "success" not in payload:
            return False
        if ToolResultErrorDetector._boolish_true(payload.get("success")):
            return True
        return False

    @staticmethod
    def ctx_has_error(ctx: AgentCallbackContext) -> bool:
        """从回调上下文推断工具调用是否发生错误。"""
        if ctx.exception is not None:
            return True
        tool_msg = getattr(ctx.inputs, "tool_msg", None)
        if tool_msg is not None:
            return ToolResultErrorDetector.has_error(getattr(tool_msg, "content", None))
        return False

    @staticmethod
    def infer_record_has_error(
        tool_result: Any,
        ctx: AgentCallbackContext,
    ) -> bool:
        """推断单次工具调用是否计入 unknown_tool 连续错误 streak。

        tool_result 能明确判定成功/失败时以其为准；仅在结果不可解析时
        才回退到 ctx.exception / tool_msg，避免成功结果被 ctx 误判为错误。
        """
        if ToolResultErrorDetector.has_error(tool_result):
            return True
        if ToolResultErrorDetector.has_explicit_success(tool_result):
            return False
        return ToolResultErrorDetector.ctx_has_error(ctx)

    @staticmethod
    def _normalize(value: Any) -> dict | None:
        if value is None:
            return None
        if isinstance(value, dict):
            return value
        model_dump = getattr(value, "model_dump", None)
        if callable(model_dump):
            dumped = model_dump()
            if isinstance(dumped, dict):
                return dumped
        if hasattr(value, "success"):
            return {
                "success": getattr(value, "success", None),
                "data": getattr(value, "data", None),
                "error": getattr(value, "error", None),
            }
        if isinstance(value, str):
            text = value.strip()
            if not text:
                return None
            if text.startswith("{"):
                try:
                    parsed = json.loads(text)
                except (TypeError, ValueError):
                    parsed = None
                if isinstance(parsed, dict):
                    return parsed
            if ToolResultErrorDetector._REPR_SUCCESS_FALSE.match(text):
                return {"success": False}
            if ToolResultErrorDetector._REPR_SUCCESS_TRUE.match(text):
                return {"success": True}
            upper = text.upper()
            for prefix in ToolResultErrorDetector._plain_error_prefixes():
                if upper.startswith(prefix):
                    return {"success": False, "error": text}
        return None

    @staticmethod
    def _dict_has_error(payload: dict, *, check_data: bool = True) -> bool:
        if "success" in payload:
            if ToolResultErrorDetector._boolish_false(payload.get("success")):
                return True
            if ToolResultErrorDetector._boolish_true(payload.get("success")):
                return False
        if (
            ToolResultErrorDetector._boolish_true(payload.get("is_error"))
            or ToolResultErrorDetector._boolish_true(payload.get("isError"))
        ):
            return True
        if ToolResultErrorDetector._boolish_false(payload.get("ok")):
            return True
        status = payload.get("status")
        if isinstance(status, str) and status.strip().lower() in ToolResultErrorDetector._ERROR_STATUSES:
            return True
        result_type = payload.get("result_type")
        if isinstance(result_type, str) and result_type.strip().lower() == "error":
            return True
        kind = payload.get("kind")
        if isinstance(kind, str) and kind.strip().lower() == "error":
            return True
        err = payload.get("error")
        if err is not None and str(err).strip() and str(err).strip().lower() != "none":
            return True
        for key in ToolResultErrorDetector._EXIT_KEYS:
            code = payload.get(key)
            if isinstance(code, int) and code != 0:
                return True
        if check_data:
            data = payload.get("data")
            if isinstance(data, dict) and ToolResultErrorDetector._dict_has_error(data, check_data=False):
                return True
        return False

    @staticmethod
    def _boolish_false(value: Any) -> bool:
        if value is False:
            return True
        return isinstance(value, str) and value.strip().lower() in {"false", "0", "no"}

    @staticmethod
    def _boolish_true(value: Any) -> bool:
        if value is True:
            return True
        return isinstance(value, str) and value.strip().lower() in {"true", "1", "yes"}


@dataclass
class ToolCallRecord:
    tool_name: str
    args_hash: str
    result_hash: str | None
    timestamp: float
    has_error: bool = False
    non_retryable: bool = False


@dataclass
class DetectionResult:
    stuck: bool = False
    level: str = ""
    detector: str = ""
    count: int = 0
    msg_key: str = ""
    tool_name: str = ""


@dataclass
class PingPongResult:
    no_progress_rounds: int = 0
    paired_tool: str | None = None
    no_progress: bool = False


class CircuitBreakerRail(DeepAgentRail):
    priority: int = 95

    _SID_KEY = "__jiuwenswarm_cb_session_id__"
    _STREAM_SID_KEY = "__jiuwenswarm_session_id__"

    def __init__(
        self,
        config: CircuitBreakerConfig | None = None,
        language: str = _DEFAULT_LANGUAGE,
    ):
        super().__init__()
        self._config = config or CircuitBreakerConfig()
        self._histories: dict[str, list[ToolCallRecord]] = {}
        self._locks: dict[str, asyncio.Lock] = {}
        self._language = _normalize_language(language)

    def set_language(self, language: str) -> None:
        """per-request 更新报错文案语言。"""
        self._language = _normalize_language(language)

    def cleanup_session(self, session_id: str = "") -> None:
        """Remove per-session history and lock for *session_id*."""
        sid = session_id or "default"
        self._histories.pop(sid, None)
        self._locks.pop(sid, None)

    def _resolve_sid(self, ctx: AgentCallbackContext) -> str:
        invoke_sid = _invoke_sid.get()
        if isinstance(invoke_sid, str) and invoke_sid:
            return invoke_sid

        sid = ctx.extra.get(self._SID_KEY)
        if isinstance(sid, str) and sid:
            return sid

        stream_sid = ctx.extra.get(self._STREAM_SID_KEY)
        if isinstance(stream_sid, str) and stream_sid:
            # Only reuse stream sid when it matches the active invoke bucket.
            if invoke_sid is None or stream_sid == invoke_sid:
                return stream_sid

        return "default"

    def _get_history(self, sid: str) -> list[ToolCallRecord]:
        history = self._histories.get(sid)
        if history is None:
            history = []
            self._histories[sid] = history
        return history

    def _get_lock(self, sid: str) -> asyncio.Lock:
        lock = self._locks.get(sid)
        if lock is None:
            lock = asyncio.Lock()
            self._locks[sid] = lock
        return lock

    def _format_message(self, result: DetectionResult) -> str:
        """按当前语言渲染检测结果文案。"""
        table = _MESSAGES.get(self._language, _MESSAGES[_DEFAULT_LANGUAGE])
        template = table.get(result.msg_key) or _MESSAGES[_DEFAULT_LANGUAGE].get(
            result.msg_key, ""
        )
        return template.format(tool_name=result.tool_name, count=result.count)

    # ------------------------------------------------------------------
    # before_invoke: 每条新消息清空当前 session 历史
    # before_tool_call: 绑定 invoke 级 sid
    # after_tool_call: 记录调用 + 检测 + 告警/中断
    # after_invoke: 清理 subagent / invoke 级状态
    # ------------------------------------------------------------------

    async def before_invoke(self, ctx: AgentCallbackContext) -> None:
        if not isinstance(ctx.inputs, InvokeInputs):
            return
        raw_conv_id = ctx.inputs.conversation_id or ""
        sid = raw_conv_id or "default"
        ctx.extra[self._SID_KEY] = sid
        _invoke_sid.set(sid)
        self._histories[sid] = []

    async def after_invoke(self, ctx: AgentCallbackContext) -> None:
        sid = _invoke_sid.get()
        if isinstance(sid, str) and sid:
            self.cleanup_session(sid)
        _invoke_sid.set(None)

    async def before_tool_call(self, ctx: AgentCallbackContext) -> None:
        sid = self._resolve_sid(ctx)
        ctx.extra[self._SID_KEY] = sid

    async def after_tool_call(self, ctx: AgentCallbackContext) -> None:
        tool_call = ctx.inputs.tool_call
        if tool_call is None:
            return

        tool_name = getattr(tool_call, "name", "")
        tool_args = getattr(tool_call, "arguments", {})
        tool_result = ctx.inputs.tool_result

        if not tool_name:
            return

        sid = self._resolve_sid(ctx)
        args_hash = self._hash_args(tool_name, tool_args)
        result_hash = self._hash_outcome(tool_result)
        has_error = ToolResultErrorDetector.infer_record_has_error(
            tool_result, ctx,
        )
        non_retryable = self._is_non_retryable_result(tool_result)

        async with self._get_lock(sid):
            history = self._get_history(sid)
            history.append(ToolCallRecord(
                tool_name=tool_name,
                args_hash=args_hash,
                result_hash=result_hash,
                timestamp=time.time(),
                has_error=has_error,
                non_retryable=non_retryable,
            ))
            if len(history) > self._config.history_size:
                self._histories[sid] = history[-self._config.history_size:]
                history = self._histories[sid]

            result = self._detect(history, tool_name, args_hash)

            if result.stuck and result.level == "critical":
                message = self._format_message(result)
                logger.error("[CircuitBreaker] %s", message)
                ctx.request_force_finish({
                    "output": message,
                    "result_type": "answer",
                })
            elif result.stuck and result.level == "warning":
                logger.warning("[CircuitBreaker] %s", self._format_message(result))

    # ------------------------------------------------------------------
    # _detect: 五种检测器按优先级依次检查
    # ------------------------------------------------------------------

    def _detect(
        self,
        history: list[ToolCallRecord],
        tool_name: str,
        args_hash: str,
    ) -> DetectionResult:
        cfg = self._config

        no_progress = self._get_no_progress_streak(history, tool_name, args_hash)
        if no_progress >= cfg.global_breaker_threshold:
            return DetectionResult(stuck=True, level="critical",
                detector="global_circuit_breaker", count=no_progress,
                msg_key="global_circuit_breaker", tool_name=tool_name)

        unknown_streak = self._get_unknown_tool_streak(history, tool_name)
        if unknown_streak >= cfg.unknown_tool_threshold:
            return DetectionResult(stuck=True, level="critical",
                detector="unknown_tool_repeat", count=unknown_streak,
                msg_key="unknown_tool_repeat", tool_name=tool_name)

        non_retryable_streak = self._get_non_retryable_streak(
            history, tool_name, args_hash,
        )
        if non_retryable_streak >= cfg.non_retryable_threshold:
            return DetectionResult(stuck=True, level="critical",
                detector="non_retryable_tool", count=non_retryable_streak,
                msg_key="non_retryable_tool", tool_name=tool_name)

        ping_pong = self._get_ping_pong_streak(history, args_hash)
        if (
            ping_pong.no_progress
            and ping_pong.no_progress_rounds >= cfg.critical_threshold
        ):
            return DetectionResult(stuck=True, level="critical",
                detector="ping_pong", count=ping_pong.no_progress_rounds,
                msg_key="ping_pong_critical", tool_name=tool_name)
        if (
            ping_pong.no_progress
            and ping_pong.no_progress_rounds >= cfg.warning_threshold
        ):
            return DetectionResult(stuck=True, level="warning",
                detector="ping_pong", count=ping_pong.no_progress_rounds,
                msg_key="ping_pong_warning", tool_name=tool_name)

        recent = self._count_recent_same(history, tool_name, args_hash)
        if recent >= cfg.warning_threshold:
            return DetectionResult(stuck=True, level="warning",
                detector="generic_repeat", count=recent,
                msg_key="generic_repeat", tool_name=tool_name)

        return DetectionResult(stuck=False)

    @staticmethod
    def _canonicalize_args_for_hash(tool_name: str, params: Any) -> Any:
        """Strip tool-specific metadata keys before args hashing."""
        if not isinstance(params, dict):
            return params
        excluded = _METADATA_ONLY_TOP_LEVEL.get(tool_name, frozenset())
        if not excluded:
            return params
        return {key: value for key, value in params.items() if key not in excluded}

    @staticmethod
    def _hash_args(tool_name: str, params: dict) -> str:
        canonical = json.dumps(
            CircuitBreakerRail._canonicalize_args_for_hash(tool_name, params),
            sort_keys=True,
            default=str,
        )
        return hashlib.sha256(f"{tool_name}:{canonical}".encode()).hexdigest()

    def _hash_outcome(self, result: Any) -> str | None:
        if result is None:
            return None
        normalized = self._normalize_result(result)
        return hashlib.sha256(
            json.dumps(normalized, sort_keys=True, default=str).encode()
        ).hexdigest()

    @staticmethod
    def _normalize_result(result: Any) -> dict:
        if isinstance(result, dict):
            content = _business_text(result.get("content"))
            output = _business_text(result.get("output"))
            error = _business_text(result.get("error"))
            normalized = {
                "content": content,
                "output": output,
                "error": error,
                "status": str(result.get("status", "")),
            }
            # 代理信封与原生 MCP 的正文在 result/data 等键里，四键视图恒为空；
            # 此时只用四键会把内容各异的结果折叠成同一常量，必须回落到完整载荷。
            if not (content or output or error):
                try:
                    normalized["payload_hash"] = stable_result_hash(result)
                except Exception:
                    # 工具回调链无外层保护，序列化失败必须 fail-open，
                    # 不能让检测器异常冒泡成任务失败。
                    logger.warning(
                        "CircuitBreakerRail payload hash failed",
                        exc_info=True,
                    )
            return normalized
        return {"raw": str(result)}

    @staticmethod
    def _is_non_retryable_result(result: Any) -> bool:
        """Detect a structured tool result that explicitly asks not to be retried."""
        return is_non_retryable_tool_result(result)

    # ------------------------------------------------------------------
    # 计数方法
    # ------------------------------------------------------------------

    def _get_no_progress_streak(
        self,
        history: list[ToolCallRecord],
        tool_name: str,
        args_hash: str,
    ) -> int:
        streak = 0
        latest_hash = None
        for record in reversed(history):
            if record.tool_name != tool_name or record.args_hash != args_hash:
                break
            if record.result_hash is None:
                break
            if latest_hash is None:
                latest_hash = record.result_hash
                streak = 1
            elif record.result_hash == latest_hash:
                streak += 1
            else:
                break
        return streak

    @staticmethod
    def _get_side_tail_streak(records: list[ToolCallRecord]) -> int:
        """从该侧最后一次调用向前，统计连续相同 result_hash 次数."""
        streak = 0
        latest_hash = None
        for record in reversed(records):
            if record.result_hash is None:
                break
            if latest_hash is None:
                latest_hash = record.result_hash
                streak = 1
            elif record.result_hash == latest_hash:
                streak += 1
            else:
                break
        return streak

    @staticmethod
    def _compute_ping_pong_no_progress_rounds(
        side_a: list[ToolCallRecord],
        side_b: list[ToolCallRecord],
    ) -> int:
        return min(
            CircuitBreakerRail._get_side_tail_streak(side_a),
            CircuitBreakerRail._get_side_tail_streak(side_b),
        )

    def _collect_alternating_streak(
        self,
        history: list[ToolCallRecord],
    ) -> tuple[list[ToolCallRecord], str | None]:
        """从末尾向前收集完整交替序列（含 last），时间正序返回."""
        if len(history) < 2:
            return [], None
        last_hash = history[-1].args_hash
        other_hash = other_name = None
        for record in reversed(history[:-1]):
            if record.args_hash != last_hash:
                other_hash = record.args_hash
                other_name = record.tool_name
                break
        if other_hash is None:
            return [], None

        streak_rev = [history[-1]]
        expect = other_hash
        for record in reversed(history[:-1]):
            if record.args_hash != expect:
                break
            streak_rev.append(record)
            expect = last_hash if expect == other_hash else other_hash
        streak_rev.reverse()
        return streak_rev, other_name

    def _get_ping_pong_streak(
        self,
        history: list[ToolCallRecord],
        _current_args_hash: str,
    ) -> PingPongResult:
        streak, paired_tool = self._collect_alternating_streak(history)
        if len(streak) < 2:
            return PingPongResult()

        hash_last = streak[-1].args_hash
        hash_other = next(r.args_hash for r in streak if r.args_hash != hash_last)

        side_last = [r for r in streak if r.args_hash == hash_last]
        side_other = [r for r in streak if r.args_hash == hash_other]

        no_progress_rounds = self._compute_ping_pong_no_progress_rounds(
            side_last, side_other,
        )
        no_progress = no_progress_rounds >= 2

        return PingPongResult(
            no_progress_rounds=no_progress_rounds,
            paired_tool=paired_tool,
            no_progress=no_progress,
        )

    def _count_recent_same(
        self,
        history: list[ToolCallRecord],
        tool_name: str,
        args_hash: str,
    ) -> int:
        return sum(
            1 for r in history
            if r.tool_name == tool_name and r.args_hash == args_hash
        )

    def _get_unknown_tool_streak(
        self,
        history: list[ToolCallRecord],
        tool_name: str,
    ) -> int:
        streak = 0
        for record in reversed(history):
            if record.tool_name != tool_name:
                break
            if not record.has_error:
                break
            streak += 1
        return streak

    def _get_non_retryable_streak(
        self,
        history: list[ToolCallRecord],
        tool_name: str,
        args_hash: str,
    ) -> int:
        streak = 0
        for record in reversed(history):
            if record.tool_name != tool_name:
                break
            if record.args_hash != args_hash:
                break
            if not record.non_retryable:
                break
            streak += 1
        return streak