# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""before_tool_call：工具参数守卫——垃圾键修复，同形态反复失败即快停。

模型可能把 JSON 片段拼接进对象键/值槽位（语法合法但键含 ``{``/``}``/``"``），
或产出无法解析的参数串，并在下游拒绝后只更换易变字段反复重试。本守卫在参数
进入工具执行前：可修复的经 ``fix_json_arguments`` 改写；不可修复的首笔放行以
保留下游工具自身的误差指引，同形态后续调用直接拒绝并附计数。契约见 B_22。
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
from typing import Any

from openjiuwen.core.single_agent.rail.base import AgentCallbackContext, AgentRail

from jiuwenswarm.agents.harness.common.skip_tool_compat import mark_skipped
from jiuwenswarm.common.utils import fix_json_arguments

logger = logging.getLogger(__name__)

_DEFAULT_THRESHOLD = 2
# 指纹 / 调用 id 表上限：防无界增长，超限整表清空（最坏只损失一次快停记忆）。
_MAX_FINGERPRINT_ENTRIES = 1024
_MAX_COUNTED_CALL_IDS = 4096
_PARSE_FAILED = object()

# 形态指纹中剔除的易变键：重试时模型只换这些字段（requestId 等），
# 掩掉后同形态调用收敛到同一指纹。
_VOLATILE_VALUE_RE = re.compile(
    r'("(?:requestId|clientRef|call_goal)"\s*:\s*)("[^"]*"|[^,}\]\s]+)',
)


def _shape_signature(raw: str) -> str:
    """非法参数串的形态指纹：掩掉易变键取值后取 SHA256 前 16 位。"""
    masked = _VOLATILE_VALUE_RE.sub(r"\1<V>", raw)
    masked = re.sub(r"\s+", " ", masked)
    return hashlib.sha256(masked.encode("utf-8", "replace")).hexdigest()[:16]


def _dict_keys_sane(value: Any) -> bool:
    """键含 ``{``/``}``/``"`` 即为"JSON 片段拼接进键槽"的损坏——语义垃圾，
    接受它会让快停永不触发；合法键不含结构性字符。"""
    if isinstance(value, dict):
        return all(
            isinstance(key, str)
            and not any(ch in key for ch in '{}"')
            and _dict_keys_sane(item)
            for key, item in value.items()
        )
    if isinstance(value, list):
        return all(_dict_keys_sane(item) for item in value)
    return True


def _read_guard_config() -> tuple[bool, int]:
    """读 ``execution_guard.tool_args_guard``；缺省开启、阈值 2。"""
    try:
        from jiuwenswarm.common.config import get_config

        guard = (get_config() or {}).get("execution_guard") or {}
        policy = guard.get("tool_args_guard") if isinstance(guard, dict) else None
        if not isinstance(policy, dict):
            policy = {}
        enabled = policy.get("enabled", True) is not False
        try:
            threshold = int(policy.get("threshold", _DEFAULT_THRESHOLD))
        except (TypeError, ValueError):
            threshold = _DEFAULT_THRESHOLD
        if threshold < 2:
            threshold = _DEFAULT_THRESHOLD
        return enabled, threshold
    except Exception:
        logger.warning("[tool_args_guard] config unreadable; using defaults", exc_info=True)
        return True, _DEFAULT_THRESHOLD


def _write_fixed_arguments(ctx: AgentCallbackContext, tool_call: Any, fixed: str) -> None:
    """把修复串写回工具调用。

    agent-core 在 before 钩子结束后会用 ``inputs.tool_args`` 无条件回写
    ``tool_call.arguments``；只改一项会被原始串覆盖，必须双写（与
    stream_event_rail 的 call_goal 双写契约一致）。
    """
    tool_call.arguments = fixed
    inputs = getattr(ctx, "inputs", None)
    if inputs is None:
        return
    if hasattr(inputs, "tool_args"):
        inputs.tool_args = fixed
    elif isinstance(inputs, dict):
        inputs["tool_args"] = fixed


class ToolArgsGuardRail(AgentRail):
    """分发前校验 tool_call.arguments：合法放行，可修复改写，同形态重复拒绝。

    priority=88：配额(95) / 权限(90) 之后、事件流(80) 之前——权限卡先于本守卫
    判定（工具级判定不受参数合法性影响），分发前完成修复/拒绝。flash 与 deep
    对等挂载（见 interface_flash._FLASH_RAIL_KEEP）。
    """

    priority: int = 88

    def __init__(self) -> None:
        # (session_id, tool_name, shape_signature) -> 命中次数
        self._counts: dict[tuple[str, str, str], int] = {}
        # 已计入计数的 (session_id, tool_call.id) 集合：resume 重放同一调用时
        # before 钩子全链重跑，重复计数会让首笔放行变成第二笔拒绝。
        self._counted_call_ids: set[tuple[str, str]] = set()

    def _reject(self, ctx: AgentCallbackContext, tool_name: str, count: int) -> None:
        mark_skipped(ctx)
        msg = (
            f"工具 {tool_name} 的参数无法解析或含结构性损坏的键（同形态第 {count} 次出现）。"
            "停止重试相同构造：请修正参数转义层级，或改用其它工具/拆小事务后重新调用。"
        )
        logger.warning(
            "[tool_args_guard] rejected unrepairable args tool=%s count=%s",
            tool_name,
            count,
        )
        if hasattr(ctx.inputs, "tool_result"):
            # 否决结果必须是 ToolOutput(success=False)：plain dict 会被框架按
            # 成功上报（ok=True），模型当成成功继续重试同一形态。
            from openjiuwen.core.foundation.llm import ToolMessage
            from openjiuwen.harness.tools.base_tool import ToolOutput

            ctx.inputs.tool_result = ToolOutput(
                success=False,
                error=msg,
                data={"code": "TOOL_ARGS_INVALID_JSON"},
            )
            ctx.inputs.tool_msg = ToolMessage(
                content=msg,
                tool_call_id=str(getattr(getattr(ctx.inputs, "tool_call", None), "id", "") or ""),
            )
        elif isinstance(ctx.inputs, dict):
            ctx.inputs["tool_result"] = {
                "success": False,
                "error": msg,
                "code": "TOOL_ARGS_INVALID_JSON",
            }

    async def before_tool_call(self, ctx: AgentCallbackContext) -> None:
        enabled, threshold = _read_guard_config()
        if not enabled:
            return
        try:
            tool_call = getattr(ctx.inputs, "tool_call", None)
            if tool_call is None:
                return
            # 非 str 载体（中断/恢复路径塞入的 InteractiveInput 等）不归本守卫管。
            raw_args = getattr(tool_call, "arguments", None)
            if not isinstance(raw_args, str) or not raw_args.strip():
                return
            try:
                parsed = json.loads(raw_args)
            except ValueError:
                parsed = _PARSE_FAILED
            if parsed is not _PARSE_FAILED:
                # 合法 JSON：object 校验键健全性，非 object 形态（数组/字符串/
                # 数字）交由工具 schema 与下游处理。
                if not isinstance(parsed, dict) or _dict_keys_sane(parsed):
                    return
            else:
                repaired = fix_json_arguments(raw_args)
                if isinstance(repaired, dict) and _dict_keys_sane(repaired):
                    _write_fixed_arguments(
                        ctx, tool_call, json.dumps(repaired, ensure_ascii=False)
                    )
                    logger.info(
                        "[tool_args_guard] repaired invalid args tool=%s",
                        getattr(tool_call, "name", "") or "",
                    )
                    return
            tool_name = str(getattr(tool_call, "name", "") or "").strip()
            session_id = str(getattr(getattr(ctx, "session", None), "session_id", "") or "")
            call_id = str(getattr(tool_call, "id", "") or "")
            id_key = (session_id, call_id) if call_id else None
            if id_key is not None and id_key in self._counted_call_ids:
                # resume 重放同一调用：不重复计数、不拒绝（首次已放行）。
                return
            fp = (session_id, tool_name, _shape_signature(raw_args))
            count = self._counts.get(fp, 0) + 1
            if len(self._counts) >= _MAX_FINGERPRINT_ENTRIES and fp not in self._counts:
                self._counts.clear()
                self._counted_call_ids.clear()
            self._counts[fp] = count
            if id_key is not None:
                if len(self._counted_call_ids) >= _MAX_COUNTED_CALL_IDS:
                    self._counted_call_ids.clear()
                self._counted_call_ids.add(id_key)
            if count >= threshold:
                self._reject(ctx, tool_name, count)
            # 首笔放行：保留下游工具自身的拒绝指引（如 PPTX_REPEATED_INVALID_OP_FIELDS）。
        except Exception:
            logger.warning("[tool_args_guard] guard failed; passing through", exc_info=True)


__all__ = ["ToolArgsGuardRail", "_shape_signature"]
