# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""before/after_tool_call：工具参数守卫——不可解析即拒，同形态重复失败即快停。

本守卫**只读不写**工具参数：权限判定与执行看到同一份参数。参数无法解析为
JSON（截断、缺值等）时直接否决并要求模型重新生成；语法合法的参数不做形状
猜测，改由下游失败信号驱动计数——同形态失败累计达阈值后，后续同形态调用在
分发前直接否决，成功即清除记录。契约见 B_22。
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
from typing import Any

from openjiuwen.core.single_agent.rail.base import AgentCallbackContext, AgentRail

from jiuwenswarm.agents.harness.common.rails.progressive_tool_rail import (
    _unwrap_tool_failure,
)
from jiuwenswarm.agents.harness.common.skip_tool_compat import mark_skipped, was_skipped

logger = logging.getLogger(__name__)

_DEFAULT_THRESHOLD = 1
# 表上限：防无界增长，超限整表清空（最坏只损失一次快停记忆）。
_MAX_FAILURE_ENTRIES = 1024
_MAX_PENDING_CALLS = 4096
_PARSE_FAILED = object()

# 形态指纹中剔除的易变键：重试时模型只换这些字段（requestId 等），掩掉后
# 同形态调用收敛到同一指纹。取值形态不限（字符串 / 数值 / 其它裸值）。
_VOLATILE_VALUE_RE = re.compile(
    r'("(?:requestId|clientRef|call_goal)"\s*:\s*)("[^"]*"|[^,}\]\s]+)',
)

_INVALID_JSON_MSG = (
    "工具 {tool} 的参数不是合法 JSON（可能被截断或缺少取值）。"
    "请重新生成完整、合法的 JSON 参数后再调用，不要重试相同参数。"
)
_REPEATED_FAILURE_MSG = (
    "工具 {tool} 相同形态的参数已多次失败。"
    "请更换参数构造方式，或改用其它工具完成该步骤，不要再重试相同形态。"
)


def _shape_signature(raw: str, parsed: Any = _PARSE_FAILED) -> str:
    """参数形态指纹：解析成功走规范化 JSON（键序稳定、嵌套易变键一并掩值），
    失败走原串；统一掩掉易变键取值后取 SHA256 前 16 位。"""
    base = raw
    if parsed is not _PARSE_FAILED:
        try:
            base = json.dumps(parsed, sort_keys=True, ensure_ascii=False)
        except (TypeError, ValueError):
            base = raw
    masked = _VOLATILE_VALUE_RE.sub(r"\1<V>", base)
    masked = re.sub(r"\s+", " ", masked)
    return hashlib.sha256(masked.encode("utf-8", "replace")).hexdigest()[:16]


def _coerce_enabled(value: Any, default: bool) -> bool:
    """配置布尔解析：接受 YAML 布尔与常见字符串写法。"""
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        text = value.strip().lower()
        if text in {"false", "0", "no", "off"}:
            return False
        if text in {"true", "1", "yes", "on"}:
            return True
    return default


def _read_guard_config() -> tuple[bool, int]:
    """读 ``execution_guard.tool_args_guard``；缺省开启、阈值 1。

    threshold 语义：同形态参数失败累计达到该次数后，后续同形态调用直接否决。
    """
    try:
        from jiuwenswarm.common.config import get_config

        guard = (get_config() or {}).get("execution_guard") or {}
        policy = guard.get("tool_args_guard") if isinstance(guard, dict) else None
        if not isinstance(policy, dict):
            policy = {}
        enabled = _coerce_enabled(policy.get("enabled", True), True)
        try:
            threshold = int(policy.get("threshold", _DEFAULT_THRESHOLD))
        except (TypeError, ValueError):
            threshold = _DEFAULT_THRESHOLD
        if threshold < 1:
            threshold = _DEFAULT_THRESHOLD
        return enabled, threshold
    except Exception:
        logger.warning("[tool_args_guard] config unreadable; using defaults", exc_info=True)
        return True, _DEFAULT_THRESHOLD


def _session_key(ctx: AgentCallbackContext) -> str:
    """会话标识：SDK Session 暴露 ``get_session_id()``，旧形态回退属性。"""
    session = getattr(ctx, "session", None)
    getter = getattr(session, "get_session_id", None)
    if callable(getter):
        try:
            return str(getter() or "")
        except Exception:
            logger.debug("[tool_args_guard] get_session_id failed", exc_info=True)
    return str(getattr(session, "session_id", "") or "")


class ToolArgsGuardRail(AgentRail):
    """参数不可解析即否决；同形态参数重复失败达阈值后在分发前否决。

    priority=88：配额(95) / 权限(90) 之后、事件流(80) 之前。守卫不改写参数，
    只否决或放行；上游已否决的调用（``was_skipped``）原样保留其结果。flash
    与 deep 对等挂载（见 interface_flash._FLASH_RAIL_KEEP）。
    """

    priority: int = 88

    def __init__(self) -> None:
        # (session_id, tool_name, shape_signature) -> 下游失败次数
        self._failures: dict[tuple[str, str, str], int] = {}
        # (session_id, tool_call.id) -> shape，等待 after 侧观察结果；
        # resume 重放同一调用时 before 钩子全链重跑，按调用 id 去重不重复登记。
        self._pending: dict[tuple[str, str], tuple[str, str, str]] = {}

    @staticmethod
    def _reject(ctx: AgentCallbackContext, tool_name: str, code: str, msg: str) -> None:
        mark_skipped(ctx)
        logger.warning("[tool_args_guard] rejected tool=%s code=%s", tool_name, code)
        if hasattr(ctx.inputs, "tool_result"):
            # 否决结果必须是 ToolOutput(success=False)：plain dict 会被框架按
            # 成功上报（ok=True），模型当成成功继续重试同一形态。
            from openjiuwen.core.foundation.llm import ToolMessage
            from openjiuwen.harness.tools.base_tool import ToolOutput

            ctx.inputs.tool_result = ToolOutput(
                success=False,
                error=msg,
                data={"code": code},
            )
            ctx.inputs.tool_msg = ToolMessage(
                content=msg,
                tool_call_id=str(getattr(getattr(ctx.inputs, "tool_call", None), "id", "") or ""),
            )
        elif isinstance(ctx.inputs, dict):
            ctx.inputs["tool_result"] = {"success": False, "error": msg, "code": code}

    async def before_tool_call(self, ctx: AgentCallbackContext) -> None:
        enabled, threshold = _read_guard_config()
        if not enabled:
            return
        try:
            if was_skipped(ctx):
                # 上游 rail 已否决：保留其结果，不覆盖拒绝原因。
                return
            tool_call = getattr(ctx.inputs, "tool_call", None)
            if tool_call is None:
                return
            # 非 str 载体（中断/恢复路径塞入的 InteractiveInput 等）不归本守卫管。
            raw_args = getattr(tool_call, "arguments", None)
            if not isinstance(raw_args, str) or not raw_args.strip():
                return
            tool_name = str(getattr(tool_call, "name", "") or "").strip()
            parsed = _PARSE_FAILED
            try:
                parsed = json.loads(raw_args)
            except ValueError:
                pass
            if parsed is _PARSE_FAILED:
                # 截断 / 缺值的参数任何修复都是猜测：不改写，直接要求重新生成。
                self._reject(
                    ctx, tool_name, "TOOL_ARGS_INVALID_JSON",
                    _INVALID_JSON_MSG.format(tool=tool_name),
                )
                return
            session_id = _session_key(ctx)
            fp = (session_id, tool_name, _shape_signature(raw_args, parsed))
            if self._failures.get(fp, 0) >= threshold:
                self._reject(
                    ctx, tool_name, "TOOL_ARGS_REPEATED_FAILURE",
                    _REPEATED_FAILURE_MSG.format(tool=tool_name),
                )
                return
            call_id = str(getattr(tool_call, "id", "") or "")
            if call_id:
                id_key = (session_id, call_id)
                if id_key not in self._pending:
                    if len(self._pending) >= _MAX_PENDING_CALLS:
                        self._pending.clear()
                    self._pending[id_key] = fp
        except Exception:
            logger.warning("[tool_args_guard] guard failed; passing through", exc_info=True)

    async def after_tool_call(self, ctx: AgentCallbackContext) -> None:
        try:
            if was_skipped(ctx):
                # 本守卫或上游否决产生的合成结果，不计入下游失败。
                return
            tool_call = getattr(ctx.inputs, "tool_call", None)
            call_id = str(getattr(tool_call, "id", "") or "")
            if not call_id:
                return
            fp = self._pending.pop((_session_key(ctx), call_id), None)
            if fp is None:
                return
            failed, _ = _unwrap_tool_failure(getattr(ctx.inputs, "tool_result", None))
            if not failed:
                self._failures.pop(fp, None)
                return
            if len(self._failures) >= _MAX_FAILURE_ENTRIES and fp not in self._failures:
                self._failures.clear()
            self._failures[fp] = self._failures.get(fp, 0) + 1
        except Exception:
            logger.warning("[tool_args_guard] result observation failed", exc_info=True)


__all__ = ["ToolArgsGuardRail", "_shape_signature"]
