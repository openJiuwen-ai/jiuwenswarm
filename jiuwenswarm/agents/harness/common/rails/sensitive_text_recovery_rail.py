# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""文本敏感 403 恢复 rail。

云上网关对输入文本做内容安全审核,主模型请求可能被 ``403 - Input text may
contain sensitive information`` 整请求拒绝。触发审核的内容留在上下文里时,
后续每次请求都会携带同一内容再次被拒,会话无法继续。

``MultimodalImageRail`` 只接管 ``input image`` 形态的审核拒绝;本 rail 接管文本
形态,分两级恢复:

1. 裁剪: 把上下文里超长的 assistant/tool 文本就地裁剪(保留首尾 + 占位标记,
   不删消息、不破坏 tool_use/tool_result 配对),然后 ``request_retry`` 重发一次。
2. 回退: 没有可裁剪消息,或裁剪重试后再次被拒时,从尾部弹出最近一个完整单元,
   注入一条说明消息后重新请求模型。说明消息告知模型刚才的内容被内容安全审核
   拦截并已移除,模型据此向用户说明情况,这次回复直接作为本轮结果,不执行工具。
   再次被拒则再回退一个单元,直到回退次数用尽;用尽后仍被拒时不再调用模型,
   本轮以固定提示收尾。

单元以一条用户消息(含框架自己写入的用户角色消息)或一条 assistant 消息为起点,
包含其后的全部工具结果。工具图片桥接消息、本 rail 注入的说明消息与固定提示属于
单元内部的附带消息,不作为单元边界。回退次数配置为 0、或首次回退时上下文里没有
可弹出的单元,异常照常上抛,由上层按既有规则归类降级。
"""

from __future__ import annotations

import logging
import os
import re
from typing import Any

from openjiuwen.core.foundation.llm import (
    OPENJIUWEN_MESSAGE_ORIGIN_HARNESS_INTERNAL,
    OPENJIUWEN_MESSAGE_ORIGIN_METADATA,
    OPENJIUWEN_MESSAGE_SOURCE_KIND_METADATA,
    AssistantMessage,
    ToolMessage,
    UserMessage,
)
from openjiuwen.core.session.stream import OutputSchema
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
# 请求级状态:值为本请求已回退的次数,与配置的上限比较,达到上限后不再回退。
# 该键存在即表示本请求处于回退收尾状态:接下来的模型回复是向用户说明情况的收尾说明,
# 不是任务结果。本 rail 据此结束本轮;其它 rail 据此不再对该回复做收尾处理
# (例如有待办未完成时的收尾提醒会把回复正文替换掉)。
ROLLBACK_COUNT_EXTRA_KEY = "_sensitive_text_recovery_rollback_count"
# 单个请求内最多回退几次的默认值;0 表示关闭第二级回退,行为与只有裁剪一级时一致。
_DEFAULT_ROLLBACK_ROUNDS = 2
# 回退后注入上下文的说明消息。审核发生在网关一侧,模型并不知道请求因何失败;
# 没有这条说明,模型会把被移除的内容当作尚未处理而重新读取,再次被拒。
_ROLLBACK_HINT = (
    "[SYSTEM_NOTICE] 刚才的部分上下文因触发模型服务的内容安全审核被拦截,已被移除,"
    "本次不会再处理。不要读取或重试刚才被拦截的文件、网页或其他内容,也不要调用任何工具。"
    "请直接向用户简要说明:本轮处理因内容安全审核而中止,可以换个说法或内容再试;"
    "本轮已执行的操作不会被撤销,之前已经生成的文件不受影响。"
)
# 回退次数用尽后仍被拒时不再调用模型,该文案既作为本轮结果返回,也作为一条助手消息留在
# 上下文里,使模型在后续对话中知道上一轮因何中止、可以据此回答用户的追问。
# 审核由模型服务商一侧执行,文案要点明来源;回退只影响对话上下文,不撤销本轮已经
# 执行过的操作,文案必须如实说明。
_ROLLBACK_NOTICE = (
    "抱歉，本轮处理被模型服务的内容安全审核拦截，已经中止，你可以换个说法再试一次。"
    "本轮已经执行的操作不会被撤销，之前已经生成的文件仍然可以正常使用。"
)
_TRUNCATION_NOTICE_PREFIX = "[TRUNCATION_NOTICE]"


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


def _is_truncation_notice(message: Any) -> bool:
    content = _read_content(message)
    return isinstance(content, str) and content.startswith(_TRUNCATION_NOTICE_PREFIX)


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


def resolve_rollback_rounds(value: Any) -> int:
    """把配置值规整为非负整数;无法解析时回落默认值。"""
    try:
        rounds = int(value)
    except (TypeError, ValueError):
        return _DEFAULT_ROLLBACK_ROUNDS
    return max(0, rounds)


def _is_unit_tail_member(message: Any) -> bool:
    """属于尾部单元内部、不构成单元边界的消息。

    工具结果、工具结果的图片桥接消息,以及本 rail 注入的说明消息与固定提示都不代表
    一段新内容;把它们当作单元边界会让一次回退只移除非触发内容,耗尽回退次数。
    """
    if isinstance(message, ToolMessage):
        return True
    metadata = getattr(message, "metadata", None)
    if isinstance(metadata, dict) and metadata.get(OPENJIUWEN_MESSAGE_SOURCE_KIND_METADATA) == "tool_media":
        return True
    return _read_content(message) in (_ROLLBACK_HINT, _ROLLBACK_NOTICE) or _is_truncation_notice(message)


def _tail_unit_size(messages: list[Any]) -> int:
    """返回尾部一个完整单元的消息条数;上下文为空或只剩非单元消息时返回 0。

    单元以一条用户消息或一条 assistant 消息为起点,包含其后的全部工具结果。
    尾部是工具结果时必须连同发起调用的 assistant 消息一起弹出:单独弹出工具结果会
    留下没有结果的工具调用,下一次请求会被模型接口拒绝。
    """
    index = len(messages) - 1
    while index >= 0 and _is_unit_tail_member(messages[index]):
        index -= 1
    return 0 if index < 0 else len(messages) - index


async def _emit_notice_text(ctx: AgentCallbackContext) -> None:
    """把固定提示作为一段正文直接发给前端。

    固定提示不是模型生成的,没有流式正文;适配层在本段已输出过其他正文时会丢弃
    收尾结果里的文字,所以先作为正文发出,收尾结果只起结束标记的作用。
    """
    try:
        await ctx.session.write_stream(
            OutputSchema(type="content_chunk", index=0, payload={"content": _ROLLBACK_NOTICE})
        )
    except Exception:
        logger.warning("[SensitiveTextRecoveryRail] emit notice text failed", exc_info=True)


class SensitiveTextRecoveryRail(DeepAgentRail):
    """文本敏感拒绝:裁剪超长历史并重试一次 → 仍被拒则逐单元回退,由模型说明后结束本轮。"""

    priority = _PRIORITY

    def __init__(self, rollback_rounds: Any = None, task_execution_rail: Any = None) -> None:
        super().__init__()
        # 单个请求内最多回退几次;每次弹出尾部一个完整单元。
        self.rollback_rounds = resolve_rollback_rounds(rollback_rounds)
        # 返回 TaskExecutionRail 实例的函数;未装配任务执行 rail 时为空。
        self._task_execution_rail = task_execution_rail
        # 承载 DeepAgentState 的 agent;回退结束本轮时据此阻止自动续跑。
        self._deep_agent: Any = None

    def init(self, agent: Any) -> None:
        self._deep_agent = agent

    async def on_model_exception(self, ctx: AgentCallbackContext) -> None:
        if not _recovery_enabled():
            return
        exc = getattr(ctx, "exception", None)
        if exc is None or not _is_text_sensitive_rejection(exc):
            return
        extra = getattr(ctx, "extra", None)
        extra = extra if isinstance(extra, dict) else None
        if extra is None:
            return
        already_retried = bool(extra.get(_GUARD_EXTRA_KEY))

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

        trimmed = 0
        if not already_retried:
            trimmed = _trim_oversize_messages(
                messages[-_TRIM_SCAN_MESSAGES:]
                if _TRIM_SCAN_MESSAGES > 0
                else messages,
                limit=_TRIM_BODY_LIMIT,
                head=_TRIM_KEEP_HEAD,
                tail=_TRIM_KEEP_TAIL,
            )
        if trimmed > 0:
            # 已重试过一次的标记同时充当护栏:裁剪后再被拒不重复裁剪。
            extra[_GUARD_EXTRA_KEY] = True
            logger.warning(
                "[SensitiveTextRecoveryRail] text-sensitive rejection; trimmed %d "
                "oversize message(s), retrying once",
                trimmed,
            )
            ctx.request_retry(delay_seconds=0)
            return
        await self._rollback_turn(ctx, messages)

    async def _rollback_turn(self, ctx: AgentCallbackContext, messages: list[Any]) -> None:
        """弹出尾部一个完整单元并注入说明消息;无法再回退时以固定提示结束本轮。"""
        if self.rollback_rounds <= 0:
            logger.info("[SensitiveTextRecoveryRail] rollback disabled by config; skip")
            return
        extra = ctx.extra
        count = extra.get(ROLLBACK_COUNT_EXTRA_KEY, 0)
        pop_size = _tail_unit_size(messages)
        # 已回退过之后不再让异常上抛:回退次数用尽,或上下文里没有更早的单元可退,
        # 都以固定提示收尾。
        if count >= self.rollback_rounds or (count > 0 and pop_size <= 0):
            logger.warning(
                "[SensitiveTextRecoveryRail] text-sensitive rejection persists after "
                "%d rollback(s); finishing this turn with notice",
                count,
            )
            await self._finish_with_notice(ctx)
            return
        if pop_size <= 0:
            logger.info("[SensitiveTextRecoveryRail] rollback unavailable: no unit; skip")
            return
        pop_messages = getattr(ctx.context, "pop_messages", None)
        if not callable(pop_messages):
            logger.info("[SensitiveTextRecoveryRail] context pop unavailable; skip rollback")
            return
        try:
            # 不以返回值做闸门:其形态因实现而异,依赖它会让回退静默失效。
            pop_messages(pop_size, with_history=True)
        except Exception:  # pragma: no cover - 弹出失败交上层降级
            logger.warning("[SensitiveTextRecoveryRail] pop messages failed", exc_info=True)
            return
        extra[ROLLBACK_COUNT_EXTRA_KEY] = count + 1
        from jiuwenswarm.agents.harness.common.rails.turn_finalizer_rail import turn_extra

        turn_extra(ctx)[ROLLBACK_COUNT_EXTRA_KEY] = count + 1
        logger.warning(
            "[SensitiveTextRecoveryRail] text-sensitive rejection persists; rolled back 1 unit, "
            "popped %d message(s) (%d/%d)",
            pop_size,
            count + 1,
            self.rollback_rounds,
        )
        if count == 0:
            # 未完成的任务段在界面上保持打开,其后发出的正文会被归入该任务卡。回退后的
            # 模型回复是向用户的说明,不是任务结果,先关闭任务段再请求模型。待办状态不改。
            # 任务执行 rail 可能未接线,或被开关关闭而未构建。
            task_rail = self._task_execution_rail() if self._task_execution_rail else None
            close_tasks = getattr(task_rail, "close_started_tasks_as_skipped", None)
            if callable(close_tasks):
                await close_tasks(ctx.session)
        await ctx.context.add_messages(
            UserMessage(
                content=_ROLLBACK_HINT,
                metadata={
                    OPENJIUWEN_MESSAGE_ORIGIN_METADATA: OPENJIUWEN_MESSAGE_ORIGIN_HARNESS_INTERNAL,
                },
            )
        )
        ctx.request_retry(delay_seconds=0)

    async def after_model_call(self, ctx: AgentCallbackContext) -> None:
        """回退后的模型回复直接作为本轮结果。

        框架在模型调用返回后、把回复写入上下文之前响应强制结束请求,因此这里自行
        把回复正文留在上下文里;模型即使输出了工具调用也不会执行。
        """
        if ROLLBACK_COUNT_EXTRA_KEY not in ctx.extra:
            return
        # 固定提示收尾后的下一次尝试在模型调用之前就已结束,本钩子仍会触发,此时没有模型回复。
        response = getattr(ctx.inputs, "response", None)
        if not isinstance(response, AssistantMessage):
            return
        content = response.content.strip() if isinstance(response.content, str) else ""
        if not content:
            content = _ROLLBACK_NOTICE
            await _emit_notice_text(ctx)
        await ctx.context.add_messages(AssistantMessage(content=content))
        self._stop_auto_continue(ctx)
        ctx.request_force_finish({"output": content, "result_type": "answer"})

    async def _finish_with_notice(self, ctx: AgentCallbackContext) -> None:
        """无法再请求模型:留下固定提示并结束本轮。"""
        await ctx.context.add_messages(AssistantMessage(content=_ROLLBACK_NOTICE))
        await _emit_notice_text(ctx)
        self._stop_auto_continue(ctx)
        # 重试请求只用于离开异常分支;下一次尝试在前置钩子之后读到强制结束请求,
        # 跳过模型调用并直接返回下面的结果。
        ctx.request_retry(delay_seconds=0)
        ctx.request_force_finish({"output": _ROLLBACK_NOTICE, "result_type": "answer"})

    def _stop_auto_continue(self, ctx: AgentCallbackContext) -> None:
        """结束本轮后不再自动续跑:清空任务计划桥接,待办文件与状态保持原样。

        ``request_force_finish`` 只结束当前 ReAct 循环;外层任务循环在任务计划里还有
        未完成项时,会用原请求再次启动任务。回退是本轮中止,等待用户主动恢复,因此
        清空任务计划让外层判定为无剩余任务。
        """
        session = getattr(ctx, "session", None)
        load_state = getattr(self._deep_agent, "load_state", None)
        save_state = getattr(self._deep_agent, "save_state", None)
        if not callable(load_state) or not callable(save_state) or session is None:
            return
        try:
            state = load_state(session)
            if getattr(state, "task_plan", None) is None:
                return
            state.task_plan = None
            save_state(session, state)
        except Exception:
            logger.warning("[SensitiveTextRecoveryRail] clear task plan failed", exc_info=True)
