# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""文本敏感 403 一次性恢复 rail。

云上网关对输入文本做内容安全审核,携带大段网页抓取内容(DeepResearch 报告
节选等)的主模型调用可能被 ``403 - Input text may contain sensitive
information`` 整请求拒绝:模型 0 chunk 结束、本轮失败;且敏感文本已在持久化
历史里,之后每一轮重发同一历史都会再 403(问题单 2026-12-25,会话
``deb58661``:14:52:42 / 16:18:15 / 16:21:48 / 16:23:55 连续四轮)。

现有 rail 覆盖缺口:``MultimodalImageRail`` 只接管 ``input image`` 形态的
审核拒绝;``stream_event_rail.on_model_exception`` 只修工具消息上下文。
本 rail 对文本形态的敏感拒绝做**恰好一次**恢复:把上下文里超长的
assistant/tool 文本就地裁剪(保留首尾 + 占位标记,不删消息、不破坏
tool_use/tool_result 配对),然后 ``request_retry`` 重发一次;重试仍被拒时
护栏命中、本 rail 不再接管,异常照常上抛,由 relay-claw 按既有规则归类
``sensitive_input``(「当前对话信息触发了敏感词校验…重新开个对话窗口」)。
"""

from __future__ import annotations

import logging
import os
import re
from typing import Any

from openjiuwen.core.foundation.llm import AssistantMessage, ToolMessage
from openjiuwen.core.single_agent.rail.base import AgentCallbackContext
from openjiuwen.harness.rails.base import DeepAgentRail

logger = logging.getLogger(__name__)

# 覆盖 403 PermissionDeniedError 与 400 ModelArts.81011 两种文本形态;
# 大小写不敏感("may"/"May")。图片形态("input image ...")不在本 rail 范围。
_TEXT_SENSITIVE_RE = re.compile(
    r"input text[^\n]{0,40}sensitive information",
    re.IGNORECASE,
)
# agent-core 按 priority 降序执行回调:82=MultimodalImageRail(先消费图片
# 形态) → 81=本 rail → 80=StreamEventRail。
_PRIORITY = 81
_TRIM_BODY_LIMIT = 6_000
_TRIM_SCAN_MESSAGES = 30
_TRIM_KEEP_HEAD = 800
_TRIM_KEEP_TAIL = 200
_TRIM_PLACEHOLDER = "\n[…已按内容安全要求裁剪…]"
_GUARD_EXTRA_KEY = "_sensitive_text_recovery_trimmed"


def _recovery_enabled() -> bool:
    """kill-switch:env 设 ``DEEPRESEARCH_SENSITIVE_TEXT_RECOVERY=0`` 时禁用。"""
    return os.environ.get("DEEPRESEARCH_SENSITIVE_TEXT_RECOVERY", "1").strip().lower() != "0"


def _is_text_sensitive_rejection(exc: Any) -> bool:
    return bool(_TEXT_SENSITIVE_RE.search(str(exc)))


def _is_trim_carrier(message: Any) -> bool:
    if isinstance(message, (AssistantMessage, ToolMessage)):
        return True
    if isinstance(message, dict):
        return str(message.get("role", "")) in {"assistant", "tool"}
    return False


def _read_content(message: Any) -> Any:
    if isinstance(message, dict):
        return message.get("content")
    return getattr(message, "content", None)


def _write_content(message: Any, content: Any) -> None:
    if isinstance(message, dict):
        message["content"] = content
    else:
        message.content = content


def _trim_oversize_messages(
    messages: list[Any],
    *,
    limit: int,
    head: int,
    tail: int,
) -> int:
    """就地裁剪 assistant/tool 消息的超长文本内容;返回裁剪条数。

    只改写 ``content`` 字符串,不删消息、不动 tool_call_id 等结构字段,
    保持 tool_use/tool_result 配对与上下文回放完整。
    """
    trimmed = 0
    for message in messages:
        if not _is_trim_carrier(message):
            continue
        content = _read_content(message)
        if not isinstance(content, str) or len(content) <= limit:
            continue
        _write_content(
            message,
            content[:head] + _TRIM_PLACEHOLDER + (content[-tail:] if tail > 0 else ""),
        )
        trimmed += 1
    return trimmed


class SensitiveTextRecoveryRail(DeepAgentRail):
    """文本敏感拒绝:裁剪超长历史 → 重试一次 → 仍失败交上层降级。"""

    priority = _PRIORITY

    async def on_model_exception(self, ctx: AgentCallbackContext) -> None:
        if not _recovery_enabled():
            return
        exc = getattr(ctx, "exception", None)
        if exc is None or not _is_text_sensitive_rejection(exc):
            return
        extra = getattr(ctx, "extra", None)
        extra = extra if isinstance(extra, dict) else None
        if extra is None or extra.get(_GUARD_EXTRA_KEY):
            # 已在本轮重试过一次:护栏命中,不再与网关对抗,交上层降级。
            return
        extra[_GUARD_EXTRA_KEY] = True

        context = getattr(ctx, "context", None)
        get_messages = getattr(context, "get_messages", None)
        if not callable(get_messages):
            logger.info(
                "[SensitiveTextRecoveryRail] context messages unavailable; skip retry"
            )
            return
        try:
            messages = list(get_messages())
        except Exception:  # pragma: no cover - 读历史失败交上层降级
            logger.warning(
                "[SensitiveTextRecoveryRail] read messages failed", exc_info=True
            )
            return

        trimmed = _trim_oversize_messages(
            messages[-_TRIM_SCAN_MESSAGES:]
            if _TRIM_SCAN_MESSAGES > 0
            else messages,
            limit=_TRIM_BODY_LIMIT,
            head=_TRIM_KEEP_HEAD,
            tail=_TRIM_KEEP_TAIL,
        )
        if trimmed == 0:
            logger.info(
                "[SensitiveTextRecoveryRail] no oversize text carrier in window; "
                "skip retry"
            )
            return
        logger.warning(
            "[SensitiveTextRecoveryRail] text-sensitive rejection; trimmed %d "
            "oversize message(s), retrying once",
            trimmed,
        )
        ctx.request_retry(delay_seconds=0)
