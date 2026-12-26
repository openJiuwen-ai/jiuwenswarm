# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Native HITL bridge for the high-level DeepResearch execution tool."""

from __future__ import annotations

import copy
import inspect
import json
import logging
import time
from typing import Any, Mapping
from uuid import uuid4

from openjiuwen.core.foundation.llm import AssistantMessage, ToolCall, ToolMessage
from openjiuwen.core.single_agent.interrupt.exception import ToolInterruptException
from openjiuwen.core.single_agent.interrupt.handler import ToolInterruptHandler
from openjiuwen.core.single_agent.interrupt.state import RESUME_USER_INPUT_KEY
from openjiuwen.core.single_agent.rail.base import AgentCallbackContext, InvokeInputs, ToolCallInputs
from openjiuwen.core.session.interaction.interactive_input import InteractiveInput
from openjiuwen.harness.prompts import PromptSection
from openjiuwen.harness.rails.base import DeepAgentRail
from openjiuwen.harness.rails.interrupt.ask_user_rail import AskUserRequest

from jiuwenswarm.agents.harness.common.rails.skill_active_state import get_session_active_skill
from jiuwenswarm.agents.harness.common.tools.deepresearch.execution import (
    _IN_FLIGHT_PHASES,
    _brief_upgrade_failure,
    _query_matches_stopped_claim,
    EXECUTION_SCHEMA,
    MODEL_RESEARCH_HANDOFF_ERRORS,
    bind_deepresearch_execution_context,
    reset_deepresearch_execution_context,
)
from jiuwenswarm.agents.harness.common.tools.deepresearch.tools import (
    _get_brief_upgrade_record,
    _get_route,
    _probe_resumable_checkpoint,
)
from jiuwenswarm.common.schema.ask_user import ask_user_response_schema
from jiuwenswarm.perf.context import (
    extract_session_id_from_callback,
    get_request_context,
    resolve_task_id,
)

DEEPRESEARCH_EXECUTION_STATE_KEY = "deepresearch_execution_states"
DEEPRESEARCH_EXECUTION_ALIAS_KEY = "deepresearch_execution_aliases"
DEEPRESEARCH_DELIVERY_INDEX_KEY = "deepresearch_delivery_index"
_TOKENS_KEY = "__deepresearch_execution_context_tokens__"
_SHORT_CIRCUIT_FIELD = "idempotent_short_circuit"
_MAX_DELIVERY_INDEX_ENTRIES = 20
_REDO_HINT = "如需重新生成该报告，请更换报告文件名（file_name）后再次发起研究。"
_TOOL_NAME = "deepresearch_execute"
_UPGRADE_SKILL_ATTEMPTED = "__deepresearch_upgrade_skill_attempted__"
_BRIEF_REFRESH_SECTION = "deepresearch_brief_refresh"
_BRIEF_REFRESH_INSTRUCTION = (
    "本轮已由服务端校验为 refresh_latest_brief：补充证据后重新交付精简报告。"
    "加载 deepresearch 技能，然后调用一次 deepresearch_execute，query 使用本轮用户的补充要求，"
    "report_type='brief'、upgrade_from_brief=False；执行工具会核对来源报告并读取原报告。"
    "必须生成并交付包含补充数据、事实依据和来源的新版精简报告文件，不要只在聊天里回答。"
    "用户所说的‘不需要重新生成完整报告’指不生成专业版，不禁止生成新版精简报告。"
    "不要升级专业版；沿用已有顶层 todo，不将研究内部步骤拆为待办，也不要重复发送工具已交付的报告。"
)

# HITL 暂停占位文案（interaction 分支写入 tool_msg）。必须注册进
# StreamEventRail 的占位模板白名单（_is_legacy_tool_interrupt_placeholder_text）：
# resume 完成后占位与 completed tool_msg 挂同一原始 tool_call_id，
# 白名单识别使孤儿清理按"占位被真实结果替换"收敛，而非 duplicate
# 规则保留占位删掉完成态（后者会让历史停留在"等待答复"）。
DEEPRESEARCH_INTERACTION_PLACEHOLDER = (
    "DeepResearch 已暂停并向用户发起结构化问答，正在等待用户答复。"
    "用户答复后本工具将自动恢复执行并返回后续结果；请勿代替用户"
    "作答，也无需重复调用本工具轮询进度。"
)

logger = logging.getLogger(__name__)


def _tool_name(ctx: AgentCallbackContext) -> str:
    if not isinstance(ctx.inputs, ToolCallInputs):
        return ""
    return str(
        ctx.inputs.tool_name
        or getattr(ctx.inputs.tool_call, "name", "")
        or ""
    ).strip()


def _tool_call_id(ctx: AgentCallbackContext) -> str:
    if not isinstance(ctx.inputs, ToolCallInputs):
        return ""
    return str(getattr(ctx.inputs.tool_call, "id", "") or "").strip()


def _load_states(session: Any) -> dict[str, dict[str, Any]]:
    if session is None:
        return {}
    value = session.get_state(DEEPRESEARCH_EXECUTION_STATE_KEY)
    if not isinstance(value, Mapping):
        return {}
    return {
        str(key): dict(state)
        for key, state in value.items()
        if isinstance(state, Mapping)
    }


def _save_states(session: Any, states: dict[str, dict[str, Any]]) -> None:
    if session is not None:
        session.update_state({DEEPRESEARCH_EXECUTION_STATE_KEY: states})


def _load_aliases(session: Any) -> dict[str, str]:
    if session is None:
        return {}
    value = session.get_state(DEEPRESEARCH_EXECUTION_ALIAS_KEY)
    if not isinstance(value, Mapping):
        return {}
    return {
        str(key): str(workflow_id)
        for key, workflow_id in value.items()
        if str(key).strip() and str(workflow_id).strip()
    }


def _save_aliases(session: Any, aliases: dict[str, str]) -> None:
    if session is not None:
        session.update_state({DEEPRESEARCH_EXECUTION_ALIAS_KEY: aliases})


def _normalize_topic(query: str) -> str:
    return " ".join(str(query or "").strip().split()).lower()


def _load_delivery_index(session: Any) -> dict[str, dict[str, Any]]:
    if session is None:
        return {}
    value = session.get_state(DEEPRESEARCH_DELIVERY_INDEX_KEY)
    if not isinstance(value, Mapping):
        return {}
    return {
        str(key): dict(entry)
        for key, entry in value.items()
        if isinstance(entry, Mapping)
    }


def _save_delivery_index(session: Any, idx: dict[str, dict[str, Any]]) -> None:
    if session is not None:
        session.update_state({DEEPRESEARCH_DELIVERY_INDEX_KEY: idx})


def _record_delivery(
    session: Any,
    workflow_id: str,
    *,
    query: str,
    file_name: str,
    conversation_id: str,
    html_style_status: str | None,
    requested_report_type: str = "brief",
    content: str = "",
) -> None:
    idx = _load_delivery_index(session)
    normalized_query = _normalize_topic(query)
    fname = str(file_name or "").strip()
    # 空键不入索引：空 query/file_name 的条目会误拦后续合法空参调用（issue #5131 审查）
    if not normalized_query or not fname:
        return
    idx[workflow_id] = {
        "query": normalized_query,
        "file_name": fname,
        "conversation_id": str(conversation_id or ""),
        "html_style_status": html_style_status,
        "requested_report_type": str(requested_report_type or "brief"),
        # 首次交付文案：短路时原样复用，避免同一事件两种呈现（CR-4）。
        "content": str(content or ""),
        "delivered_at": time.time(),
    }
    # 索引随研究次数单调增长，而 state 通道每轮都携带全量索引；按交付时间
    # 只保留最近 N 条（CR-5）。
    if len(idx) > _MAX_DELIVERY_INDEX_ENTRIES:
        stale = sorted(
            idx, key=lambda key: idx[key].get("delivered_at") or 0.0
        )[: len(idx) - _MAX_DELIVERY_INDEX_ENTRIES]
        for key in stale:
            del idx[key]
    _save_delivery_index(session, idx)
    logger.info(
        "[deepresearch_execution_rail] recorded delivery workflow_id=%s "
        "conversation_id=%s",
        workflow_id,
        str(conversation_id or ""),
    )


def _lookup_delivery(
    session: Any,
    *,
    query: str,
    file_name: str,
    requested_report_type: str = "",
) -> dict[str, Any] | None:
    """同会话×同主题×同 file_name 已交付则返回交付条目，否则 None。

    主题按 _normalize_topic 归一化后比较（两侧均归一化），消除大小写/空白差异。
    空 query 或空 file_name 不参与匹配——空键不应拦截合法研究（issue #5131 审查）。
    requested_report_type 为本次调用的显式报告类型：与交付条目不同则不命中，
    否则同主题同 file_name 换类型（如 brief→professional）会被短路吞掉（CR-3）；
    未显式给出类型时沿用原幂等守卫。同键多条时取最近一次交付（强制重跑会追加
    新 workflow_id 条目）。
    """
    topic = _normalize_topic(query)
    fname = str(file_name or "").strip()
    if not topic or not fname:
        return None
    requested_type = str(requested_report_type or "").strip()
    entries = list(_load_delivery_index(session).values())
    for entry in reversed(entries):
        if (
            _normalize_topic(str(entry.get("query") or "")) != topic
            or str(entry.get("file_name") or "").strip() != fname
        ):
            continue
        if requested_type and requested_type != str(
            entry.get("requested_report_type") or "brief"
        ):
            continue
        return dict(entry)
    # 漏拦可观测：同主题已有交付但 file_name/报告类型不同，本次视为新任务正常
    # 执行，记录对比日志以便评估守卫命中率（CR-2）。
    delivered_file_names = [
        str(entry.get("file_name") or "")
        for entry in entries
        if _normalize_topic(str(entry.get("query") or "")) == topic
    ]
    if delivered_file_names:
        logger.info(
            "[deepresearch_execution_rail] delivery miss: same topic with "
            "different file_name/report_type query=%s file_name=%s delivered=%s",
            topic,
            fname,
            delivered_file_names,
        )
    return None


def _workflow_id(session: Any, tool_call_id: str) -> str:
    return _load_aliases(session).get(tool_call_id, tool_call_id)


def _history_tool_call_id(tool_call_id: str, workflow_id: str) -> str:
    """tool_msg 应挂的历史 tool_call_id：须与 assistant 消息 tool_calls
    的原始 id 对齐，否则被 StreamEventRail 孤儿清理删除。

    resume 执行时 ctx.inputs.tool_call 是 TIE 克隆件，id 已被改写为
    interaction_id（{workflow_id}_interaction_N），须映射回原始 id。
    bridge 场景（模型换新 id 重试被桥接旧 state）例外：本次调用 id
    本身就是历史 id，原样保留——故按 interaction 后缀模式判断，而非
    "是否在 aliases 中"（bridge 的 alias 不带该后缀）。
    """
    if workflow_id and tool_call_id.startswith(f"{workflow_id}_interaction_"):
        return workflow_id
    return tool_call_id


# 修复点3.2：error 相位入桥候选。取消转译的 stopped 写入（phase=new）
# 被同 revision 的 error 覆盖写吞掉时，旧 state 实际存有可恢复停止快照，
# error 候选仍可桥回复用。cancelled 是用户显式放弃的死终态，不入候选。
_BRIDGE_CANDIDATE_PHASES = _IN_FLIGHT_PHASES | {"new", "error"}


def _tool_args(ctx: AgentCallbackContext) -> dict[str, Any]:
    if not isinstance(ctx.inputs, ToolCallInputs):
        return {}
    args = getattr(ctx.inputs.tool_call, "arguments", None)
    if isinstance(args, str):
        try:
            args = json.loads(args)
        except (TypeError, ValueError):
            return {}
    return dict(args) if isinstance(args, Mapping) else {}


def _bridge_stale_workflow(
    session: Any,
    tool_call_id: str,
    states: Mapping[str, Mapping[str, Any]],
    query: str,
    conversation_id: str,
) -> str:
    """state miss 兜底桥：新 tool_call_id 桥回旧 workflow state。

    硬中断（用户停止/进程被杀）会把 in-flight state 遗留在旧
    tool_call_id 下；模型重试换了新 tool_call_id 时 state 读不到，
    昂贵研究会被全新重跑。这里过五守卫 + 探针门后写 alias 桥接
    新旧 id，使本次调用复用旧 state 直通续跑。返回桥接到的
    workflow_id，未桥接返回空串。

    守卫：① state miss（调用方保证）；② 候选 phase ∈ in-flight ∪
    new ∪ error（wait_feedback/wait_outline 卡由交互卡 id 自带 alias，
    不入候选；cancelled 是显式放弃的死终态，不入候选）；③ query 与
    停止认领同口径；④ 显式 conversation_id 不抢别的会话；⑤ 过滤后
    唯一。探针门：in-flight 候选须存在优雅停止快照（防活子进程交叉
    写坏）才桥；error 候选放行停止快照与交互中断快照（修复8：error
    写入可能覆盖原 wait_* 相位，残留的中断快照可桥接后由 execution
    重弹原交互卡；子进程已失败退出无交叉写坏风险）；new 相位候选免
    门（停止终态已返回，子进程必已退出）。
    """
    if tool_call_id in states:
        return ""
    incoming_cid = str(conversation_id or "").strip()
    candidates: list[tuple[str, Mapping[str, Any], str]] = []
    for workflow_id, state in states.items():
        phase = str(state.get("phase") or "")
        if phase not in _BRIDGE_CANDIDATE_PHASES:
            continue
        if not _query_matches_stopped_claim(query, state):
            continue
        state_cid = str(state.get("conversation_id") or "").strip()
        if incoming_cid and incoming_cid != state_cid:
            continue
        candidates.append((workflow_id, state, phase))
    verified: list[tuple[str, Mapping[str, Any], str]] = []
    for workflow_id, state, phase in candidates:
        if phase != "new":
            state_cid = str(state.get("conversation_id") or "").strip()
            probe = _probe_resumable_checkpoint(state_cid) if state_cid else None
            # 修复8：error 相位放行停止快照与交互中断快照；in-flight
            # 相位仍硬要求 stopped 优雅停止快照（防活子进程交叉写坏）。
            if phase == "error":
                if not isinstance(probe, Mapping):
                    logger.warning(
                        "[deepresearch_execution_rail] bridge rejected: "
                        "candidate state has no resumable checkpoint; "
                        "tool_call_id=%s workflow_id=%s phase=%s",
                        tool_call_id,
                        workflow_id,
                        phase,
                    )
                    continue
            elif not (isinstance(probe, Mapping) and probe.get("stopped")):
                logger.warning(
                    "[deepresearch_execution_rail] bridge rejected: "
                    "candidate state has no stopped snapshot; "
                    "tool_call_id=%s workflow_id=%s phase=%s",
                    tool_call_id,
                    workflow_id,
                    phase,
                )
                continue
        verified.append((workflow_id, state, phase))
    if not verified:
        return ""
    if len(verified) > 1:
        logger.warning(
            "[deepresearch_execution_rail] bridge rejected: multiple "
            "candidate states; tool_call_id=%s candidates=%s",
            tool_call_id,
            sorted(workflow_id for workflow_id, _, _ in verified),
        )
        return ""
    workflow_id, state, phase = verified[0]
    aliases = _load_aliases(session)
    aliases[tool_call_id] = workflow_id
    _save_aliases(session, aliases)
    logger.info(
        "[deepresearch_execution_rail] bridged tool_call_id=%s to stale "
        "workflow_id=%s phase=%s conversation_id=%s",
        tool_call_id,
        workflow_id,
        phase,
        str(state.get("conversation_id") or ""),
    )
    return workflow_id


def _interaction_tool_call(tool_call: Any, interaction_id: str) -> Any:
    model_copy = getattr(tool_call, "model_copy", None)
    cloned = model_copy(deep=True) if callable(model_copy) else copy.deepcopy(tool_call)
    cloned.id = interaction_id
    return cloned


def _clone_tool_call_with_id(tool_call: Any, new_id: str) -> Any:
    model_copy = getattr(tool_call, "model_copy", None)
    cloned = model_copy(deep=True) if callable(model_copy) else copy.deepcopy(tool_call)
    cloned.id = new_id
    return cloned


def _resume_input(ctx: AgentCallbackContext, tool_call_id: str) -> Any:
    value = getattr(ctx, "extra", {}).get(RESUME_USER_INPUT_KEY)
    session = getattr(ctx, "session", None)
    workflow_id = _workflow_id(session, tool_call_id)
    state = _load_states(session).get(workflow_id, {})
    waiting = state.get("phase") in {"wait_feedback", "wait_outline"}
    # handler 会重放整个中断批次；只有一份答复并不代表它属于本工具。
    # 恢复时调用 id 可以回到 workflow id，但答复仍须绑定当前代际的卡片。
    expected_id = (
        f"{workflow_id}_interaction_{int(state.get('revision') or 0)}"
        if waiting else tool_call_id
    )
    if isinstance(value, InteractiveInput):
        return value.user_inputs.get(expected_id)
    if isinstance(value, Mapping) and expected_id in value:
        return value[expected_id]
    # 等待中的卡片不接收无归属的裸答案；旧卡丢失绑定时重挂当前卡，
    # 保留原研究 checkpoint，而不是凭形状/唯一条目猜测来源。
    return None if waiting else value


def _result_payload(value: Any) -> dict[str, Any] | None:
    detailed_output = getattr(value, "detailed_output", None)
    if isinstance(detailed_output, Mapping):
        value = detailed_output
    return dict(value) if isinstance(value, Mapping) else None


class DeepResearchExecutionRail(DeepAgentRail):
    """Persist the workflow state and turn tool envelopes into native HITL."""

    # Higher priorities run first. Convert the envelope before
    # JiuSwarmStreamEventRail(priority=80), so the stream rail sees the native
    # interrupt and does not leak the internal envelope as a tool result.
    priority = 81

    def __init__(
        self, *, model_provider, materials_context_provider=None, mcp_context_provider=None,
        request_route_provider=None,
    ):
        super().__init__()
        self._model_provider = model_provider
        self._materials_context_provider = materials_context_provider
        self._mcp_context_provider = mcp_context_provider
        self._request_route_provider = request_route_provider
        self._agent_id = "jiuwenswarm"
        self.system_prompt_builder: Any = None

    def init(self, agent: Any) -> None:
        self.system_prompt_builder = getattr(agent, "system_prompt_builder", None)
        card = getattr(agent, "card", None)
        self._agent_id = str(
            getattr(card, "id", "")
            or getattr(card, "name", "")
            or "jiuwenswarm"
        ).strip()

    def uninit(self, agent: Any) -> None:
        builder = getattr(agent, "system_prompt_builder", None) or self.system_prompt_builder
        if builder is not None:
            builder.remove_section(_BRIEF_REFRESH_SECTION)
        self.system_prompt_builder = None

    def _followup_binding(
        self, ctx: AgentCallbackContext, session_id: str | None,
    ) -> tuple[Mapping[str, Any] | None, dict[str, Any]]:
        if self._request_route_provider is not None:
            # The adapter passes the request ID with the invocation. A reused
            # runner's ContextVar or a concurrent request's route may be stale.
            run_context = ctx.extra.get("run_context")
            run_extra = getattr(run_context, "extra", None)
            request_id = run_extra.get("request_id") if isinstance(run_extra, Mapping) else None
            route = self._request_route_provider()
            if not session_id or route.get("session_id") != session_id:
                return None, {}
            if not request_id or route.get("request_id") != request_id:
                return None, {}
            followup = route.get("deepresearch_followup")
        else:
            request_context = get_request_context(session_id=session_id) or {}
            followup = request_context.get("deepresearch_followup")
            route = _get_route()
            if route.get("request_id") != request_context.get("request_id"):
                route = {}
        return followup if isinstance(followup, Mapping) else None, route

    async def before_model_call(self, ctx: AgentCallbackContext) -> None:
        builder = getattr(getattr(ctx, "agent", None), "system_prompt_builder", None)
        if builder is not None:
            self.system_prompt_builder = builder
        builder = self.system_prompt_builder
        # Agent instances can be reused: refresh instructions belong to one request.
        if builder is not None:
            builder.remove_section(_BRIEF_REFRESH_SECTION)
        session_id = extract_session_id_from_callback(ctx)
        followup, route = self._followup_binding(ctx, session_id)
        if followup is None:
            return
        if followup.get("action") == "upgrade_latest_brief":
            await self._prepare_upgrade_skill(ctx, session_id, route, followup)
            return
        if builder is None or followup.get("action") != "refresh_latest_brief":
            return
        language = getattr(builder, "language", "cn") or "cn"
        builder.add_section(PromptSection(
            name=_BRIEF_REFRESH_SECTION,
            content={language: _BRIEF_REFRESH_INSTRUCTION},
            priority=121,
        ))

    async def _prepare_upgrade_skill(
        self,
        ctx: AgentCallbackContext,
        session_id: str | None,
        route: dict[str, Any],
        followup: Mapping[str, Any],
    ) -> None:
        agent = getattr(ctx, "agent", None)
        ability_manager = getattr(agent, "ability_manager", None)
        inputs = getattr(ctx, "inputs", None)
        if not session_id or ctx.session is None or ctx.context is None:
            return
        if ability_manager is None or ctx.has_force_finish_request or ctx.extra.get(_UPGRADE_SKILL_ATTEMPTED):
            return
        if (
            getattr(inputs, "react_iteration", None) != 1
            or route.get("session_id") != session_id
            or not route.get("request_id")
        ):
            return
        if get_session_active_skill(session_id) == "deepresearch":
            return
        ctx.extra[_UPGRADE_SKILL_ATTEMPTED] = True
        failure = _brief_upgrade_failure(
            _get_brief_upgrade_record(route), str(followup.get("source_report_id") or "").strip(),
        )
        if failure:
            code, content = failure
            ctx.request_force_finish({"result_type": "error", "error_code": code, "output": content})
            return

        # Go through AbilityManager so permission, cancellation and skill
        # lifecycle hooks see the same call as if the model selected skill_tool.
        call = ToolCall(
            id=f"deepresearch-upgrade-{uuid4().hex}", type="function", name="skill_tool",
            arguments='{"skill_name":"deepresearch","relative_file_path":"SKILL.md"}',
        )
        results = await ability_manager.execute(ctx=ctx, tool_call=call, session=ctx.session)
        if ctx.has_force_finish_request:
            return
        result, tool_message = results[0] if results else (None, None)
        assistant = AssistantMessage(content="", tool_calls=[call])
        if isinstance(result, ToolInterruptException):
            # Commit regular tool HITL state so an approval resumes this call.
            await ctx.context.add_messages(assistant)
            handler = ToolInterruptHandler(agent)
            query = next(
                (message.content for message in reversed(getattr(inputs, "messages", None) or ())
                 if message.role == "user" and isinstance(message.content, str)),
                "",
            )
            interruption, payloads = handler.build_interrupt_state(results, [call], assistant, 0, query)
            interrupted = await handler.commit_interrupt(
                interruption, ctx.context, ctx.session, InvokeInputs(query=query), payloads,
            )
            ctx.request_force_finish(interrupted)
            return
        if (
            getattr(result, "success", None) is not True or tool_message is None
            or get_session_active_skill(session_id) != "deepresearch"
        ):
            ctx.request_force_finish({
                "result_type": "error",
                "error_code": "brief_upgrade_skill_unavailable",
                "output": "无法加载 DeepResearch 技能，请检查技能是否可用及当前会话的授权后重试。",
            })
            return
        await ctx.context.add_messages([assistant, tool_message])
        logger.info("[DeepResearch] restored skill for brief upgrade request_id=%s", route["request_id"])

    async def before_tool_call(self, ctx: AgentCallbackContext) -> None:
        if _tool_name(ctx) != _TOOL_NAME:
            return
        tool_call_id = _tool_call_id(ctx)
        workflow_id = _workflow_id(ctx.session, tool_call_id)
        states = _load_states(ctx.session)
        session_id = extract_session_id_from_callback(ctx)
        request_context = get_request_context(session_id=session_id)
        deepresearch_followup, route = self._followup_binding(ctx, session_id)
        args = _tool_args(ctx)
        is_upgrade = deepresearch_followup is not None or args.get("upgrade_from_brief") is True
        if workflow_id not in states and not is_upgrade:
            # state miss 兜底桥：硬中断丢失 conversation_id 后模型换新
            # tool_call_id 重试时，桥回旧 workflow state 直通续跑。
            workflow_id = _bridge_stale_workflow(
                ctx.session,
                tool_call_id,
                states,
                query=str(args.get("query") or ""),
                conversation_id=str(args.get("conversation_id") or ""),
            ) or workflow_id

        def save_state(state: dict[str, Any]) -> None:
            current = _load_states(ctx.session)
            current[workflow_id] = dict(state)
            _save_states(ctx.session, current)

        # 幂等守卫：同会话×同主题×同 file_name 已交付则短路返回「已完成」，
        # 不进入 bind_deepresearch_execution_context，阻止报告交付后重复执行（issue #5131）。
        # workflow_id not in states：进行中 workflow 的续跑不走短路，避免吞掉用户答复
        # 与残留 state（atomgit-bot 审查 Issue 2）。
        # not is_upgrade：升级/追问会用 original_query 覆盖本次 query，与已交付 brief
        # 条目同键，命中短路会把「升级专业版」当成已完成吞掉（renquanjia 审查 CR-005）。
        requested_type = str(
            args.get("report_type")
            or (request_context or {}).get("requested_report_type")
            or ""
        ).strip()
        hit = _lookup_delivery(
            ctx.session,
            query=str(args.get("query") or ""),
            file_name=str(args.get("file_name") or ""),
            requested_report_type=requested_type,
        )
        # The legacy delivery index has no artifact paths for downstream todos.
        allow_legacy_delivery = args.get("task_mode") != "main_agent" and not is_upgrade
        if allow_legacy_delivery and hit is not None and workflow_id not in states:
            from jiuwenswarm.agents.harness.common.tools.deepresearch.execution import (
                _completion_content,
                _persist_delivered_state,
                _result,
            )

            completion_text = str(hit.get("content") or "").strip()
            if not completion_text:
                completion_text = _completion_content(
                    {"file_name": str(hit.get("file_name") or "")},
                    hit.get("html_style_status"),
                )
            # 短路会吞掉「重新研究同一主题」的合法请求，文案须给出可自愈的重做
            # 通道（曹凯淇审查 CR-1）。
            completion_text = f"{completion_text}\n\n{_REDO_HINT}"
            short_state = _persist_delivered_state(
                ctx,
                workflow_id=workflow_id,
                conversation_id=str(hit.get("conversation_id") or ""),
                query=str(args.get("query") or ""),
                file_name=str(hit.get("file_name") or ""),
                requested_report_type=str(
                    requested_type or hit.get("requested_report_type") or "brief"
                ),
            )
            ctx.inputs.tool_result = _result(
                "completed",
                short_state,
                content=completion_text,
                **{_SHORT_CIRCUIT_FIELD: True},
            )
            ctx.inputs.tool_msg = ToolMessage(
                content=completion_text,
                tool_call_id=tool_call_id,
            )
            ctx.request_force_finish(
                {"output": completion_text, "result_type": "answer"}
            )
            logger.info(
                "[deepresearch_execution_rail] idempotent short-circuit "
                "tool_call_id=%s conversation_id=%s",
                tool_call_id,
                str(hit.get("conversation_id") or ""),
            )
            # 跳过工具方法体靠上面的 request_force_finish：@rail wrapper 在 before
            # 钩子之后检查 has_force_finish_request，命中则消费请求并直接返回
            # force_finish 的 result（无请求时才是 None），方法体不执行。
            # 不能写共享 ctx.extra["_skip_tool"]——该标记由 AbilityManager 在
            # _railed_execute_single_tool_call 方法体入口按名 pop，本调用走不到
            # pop，标记会残留并被同轮并行 tool call 误消费（工具静默返回空结果）。
            # 短路标识只放本次 tool_result（_SHORT_CIRCUIT_FIELD），after_tool_call
            # 读 payload 后 early-return：取消路径会跳过 after 回调，不落共享 extra
            # 也就不存在残留键（renquanjia 审查 Issue 6）。
            return

        model = self._model_provider() if callable(self._model_provider) else None
        request_id = str(route.get("request_id") or (request_context or {}).get("request_id") or "").strip()
        requested_report_type = (request_context or {}).get("requested_report_type")
        mcp_servers = self._mcp_context_provider() if callable(self._mcp_context_provider) else None
        if inspect.isawaitable(mcp_servers):
            mcp_servers = await mcp_servers
        materials_context = (
            self._materials_context_provider()
            if callable(self._materials_context_provider)
            else None
        )
        if inspect.isawaitable(materials_context):
            materials_context = await materials_context
        token = bind_deepresearch_execution_context(
            tool_call_id=workflow_id,
            # 帧原始 id（重写前）：bridge/alias 场景与 workflow_id 不同，
            # 工具侧产物心跳按双键写入，看门狗按帧键查询必命中（评审 2026-12-26）。
            frame_tool_call_id=tool_call_id,
            state=states.get(workflow_id),
            user_input=_resume_input(ctx, tool_call_id),
            model=model,
            save_state=save_state,
            agent_id=self._agent_id,
            request_id=request_id,
            parent_task_id=resolve_task_id(request_ctx=request_context) or "",
            requested_report_type=requested_report_type,
            deepresearch_followup=deepresearch_followup,
            materials_context=materials_context,
            mcp_servers=mcp_servers,
            mcp_context_provider=self._mcp_context_provider,
            load_state=lambda: _load_states(ctx.session).get(workflow_id),
        )
        # B: 打断续跑时 harness 用 interaction_id 续跑，终端 chat.tool_result 会携带
        # interaction_id，原始 tool_call_id 的 chat.tool_call 永远等不到配对结果，
        # open_calls/pending 泄漏 -> 下一轮 LLM 误判「研究未完成」触发重弹问题/重跑。
        # 这里把 tool_call.id 重写回 workflow_id（经 alias 解析的原始 id），使
        # StreamEventRail(priority=80) 发出的 chat.tool_call/chat.tool_result 都对齐原始 id。
        # bridge 场景（模型换新 id 重试被桥接旧 state）例外：本次调用 id 本身就是
        # 历史 id，原样保留——按 interaction 后缀模式判断，而非"是否在 aliases 中"
        # （bridge 的 alias 不带该后缀），否则 tool_msg.tool_call_id 会被改写成旧
        # workflow_id 而与 assistant 消息 tool_calls 的新 id 不匹配（issue #5131 回归）。
        original_workflow_id = workflow_id
        if (
            tool_call_id != original_workflow_id
            and tool_call_id.startswith(f"{original_workflow_id}_interaction_")
        ):
            try:
                ctx.inputs.tool_call.id = original_workflow_id
            except (AttributeError, TypeError):
                # 不可变 tool_call 兜底：clone 一份再赋 id（参考 _interaction_tool_call 的 model_copy/deepcopy）
                ctx.inputs.tool_call = _clone_tool_call_with_id(
                    ctx.inputs.tool_call, original_workflow_id
                )
            tool_call_id = original_workflow_id  # 后续 tokens/cleanup 都用原始 id
        tokens = ctx.extra.setdefault(_TOKENS_KEY, {})
        tokens[tool_call_id] = token

    async def after_tool_call(self, ctx: AgentCallbackContext) -> None:
        if _tool_name(ctx) != _TOOL_NAME:
            return
        try:
            payload = _result_payload(ctx.inputs.tool_result)
            if payload is None:
                return
            if payload.get(_SHORT_CIRCUIT_FIELD) is True:
                return
            if payload.get("schema_version") != EXECUTION_SCHEMA:
                return
            if payload.get("kind") == "in_progress":
                return  # A concurrent caller must not overwrite or finish the active workflow.
            tool_call_id = _tool_call_id(ctx)
            workflow_id = _workflow_id(ctx.session, tool_call_id)
            # tool_msg 必须挂历史原始 id（resume 时 ctx 携带的是 TIE
            # 克隆件的 interaction_id），否则被孤儿清理删除
            history_id = _history_tool_call_id(tool_call_id, workflow_id)
            state = payload.get("state")
            states = _load_states(ctx.session)
            if isinstance(state, Mapping):
                states[workflow_id] = dict(state)
                _save_states(ctx.session, states)

            if payload.get("kind") == "interaction":
                interaction = payload.get("interaction")
                if not isinstance(interaction, Mapping):
                    return
                questions = interaction.get("questions")
                if not isinstance(questions, list):
                    return
                request = AskUserRequest(
                    message=str(interaction.get("query") or ""),
                    payload_schema=ask_user_response_schema(),
                    questions=questions,
                )
                revision = int(state.get("revision") or 0) if isinstance(state, Mapping) else 0
                interaction_id = f"{workflow_id}_interaction_{revision}"
                aliases = _load_aliases(ctx.session)
                aliases[interaction_id] = workflow_id
                _save_aliases(ctx.session, aliases)
                ctx.inputs.tool_result = ToolInterruptException(
                    request=request,
                    tool_call=_interaction_tool_call(
                        ctx.inputs.tool_call,
                        interaction_id,
                    ),
                )
                # 修复点1a：interaction 占位 JSON 不再裸入 LLM 历史。tool_msg
                # 置 None 会回落到原始 result[1]（完整占位 JSON，泄露内部
                # state/revision 等实现细节），改为面向模型的口径；TIE 改写
                # 保持不变，打断/恢复流程不受影响。tool_call_id 必须用原始
                # 调用 id，与 assistant 消息中的 tool_calls 对齐。
                ctx.inputs.tool_msg = ToolMessage(
                    content=DEEPRESEARCH_INTERACTION_PLACEHOLDER,
                    tool_call_id=history_id,
                )
                return

            if payload.get("kind") == "stopped":
                # 优雅停止：保留执行状态（execution 已把 phase 回落为 new 并
                # 保留 conversation_id），不弹终态清理；下一次调用凭 probe
                # 认领停止快照直通续跑。也不 force finish——外层请求正被
                # 用户停止，无需再产出回答。
                # 修复11：stopped 结果完整 JSON（含内部 state/revision 与
                # "请再次调用本工具恢复"邀请文案）不再裸入 LLM 历史——
                # 生产事故中模型读到该邀请后自主重启了已被用户停止的
                # 研究。改写为禁止自动重启的面向模型口径，且不含
                # conversation_id（切断模型拿 cid 直通重启的最短路径）；
                # 用户明确要求继续时模型凭原主题 query 重调，修复9' 的
                # 扫库认领会自动认领停止快照。恢复入口统一 skill_tool 重载
                # 指引（2026-11-03 改版：原 stream 回落双指引与 SKILL.md
                # 降级规则打架，门控拒绝被误读为入口未开放而直降模型研究
                # 路径；统一口径后 Main Agent 不再触碰 deepresearch_stream）。
                # 2026-11-05 B+ 补强：线上 9973ed6e 会话中排队 55s 的
                # “继续”晚于备选方案回复投递，被模型误读为采纳方案而
                # 转走模型自主研究路径；文案与 execution._stopped_result
                # 同步增加停止定性（用户主动、非故障/非历史失败）、
                # “继续”优先于备选方案解读、消息信封 timestamp 时序
                # 意识三重防御。
                ctx.inputs.tool_msg = ToolMessage(
                    content=(
                        "DeepResearch 任务已被用户停止，执行进度已保存。"
                        "停止是用户的主动操作，不代表系统故障、超时或会话"
                        "残留，也不要因记忆中该主题曾有失败记录而绕过研究"
                        "工具。请勿代替用户决定继续，也不要自动重新调用"
                        "研究工具；仅当用户明确要求继续该研究时才恢复执行："
                        "再次调用 deepresearch_execute（传入原研究主题即可"
                        "自动认领停止快照）；若该工具当前不可见，先调用 "
                        "skill_tool(skill_name=\"deepresearch\") 重新加载本"
                        "技能，再按上述方式调用。恢复将从停止处继续，已完成"
                        "阶段不会重跑。用户回复“继续”“继续研究”即属明确"
                        "要求继续：即使你曾向用户提供过备选方案，也应优先"
                        "按上述方式续跑，而非将其理解为采纳备选方案或改走"
                        "模型自主研究路径。另注意用户消息信封自带 "
                        "timestamp，晚于你最近一条回复到达的消息未必是对"
                        "该回复的回应，解读用户意图前先核对消息时序。"
                    ),
                    tool_call_id=history_id,
                )
                return

            # 仅记录已交付报告，供下一轮同主题×同 file_name 调用去重（issue #5131）。
            # standalone 的 completed 结果可以省略 report_delivered，因为已在工具内确认交付。
            if (
                payload.get("kind") == "completed"
                and isinstance(state, Mapping)
                and payload.get("report_delivered", state.get("task_mode") != "main_agent") is True
            ):
                _record_delivery(
                    ctx.session,
                    workflow_id,
                    query=str(state.get("query") or ""),
                    file_name=str(state.get("file_name") or ""),
                    conversation_id=str(state.get("conversation_id") or ""),
                    html_style_status=payload.get("html_style_status"),
                    requested_report_type=str(
                        state.get("requested_report_type") or "brief"
                    ),
                    content=(
                        payload.get("content")
                        if isinstance(payload.get("content"), str)
                        else ""
                    ),
                )
            fallback = payload.get("fallback")
            model_handoff = (
                payload.get("kind") == "error"
                and payload.get("error_code") in MODEL_RESEARCH_HANDOFF_ERRORS
                and isinstance(state, Mapping)
                and state.get("model_research_fallback") is True
                and isinstance(fallback, Mapping)
                and fallback.get("mode") == "model_research"
            )
            # fix-4c：error 终态不再弹 state（参照 stopped 终态的保留范式）。
            # error 写入可能覆盖原 wait_* 相位（execution.py 修复点3.2：取消
            # 转译的 stopped 写入被同 revision 的 error 覆盖写吞掉），其
            # checkpoint 残留可恢复快照（stopped 直通续跑 / 中断交互卡重弹 /
            # salvage 止损）。弹掉 state 后下一次调用 state miss → 无 bridge
            # 候选 → 全新 cid 从头重跑（生产事故 10-27 双轮场景：暂停后续跑
            # 丢上下文、研究全部重来）。保留后由 _bridge_stale_workflow 的
            # error 相位候选（探针门已放行中断快照）桥接续跑。防死锁配套：
            # execution 判死路已把 phase 回落 new（同 _stopped_result），
            # 换主题/重新发起不会被 error 相位反复判死。completed/cancelled
            # 仍是干净终态，维持清弹。
            error_terminal = payload.get("kind") == "error"
            if not (
                model_handoff
                or error_terminal
                or (isinstance(state, Mapping) and state.get("materials_prepared"))
            ):
                states.pop(workflow_id, None)
            _save_states(ctx.session, states)
            aliases = {
                alias: target
                for alias, target in _load_aliases(ctx.session).items()
                if target != workflow_id
            }
            _save_aliases(ctx.session, aliases)
            if model_handoff:
                # Leave the tool envelope in the normal Core tool-result path.
                # The next main-model turn follows the Skill, using existing tools.
                return
            content = payload.get("content")

            if isinstance(state, Mapping) and state.get("task_mode") == "main_agent":
                completed = payload.get("kind") == "completed"
                message = {
                    "status": "completed" if completed else str(payload.get("kind") or "error"),
                    "content": content,
                    "report_files": payload.get("report_files", []) if completed else [],
                    "report_prepared": payload.get("report_prepared", False) if completed else False,
                    "report_delivered": payload.get("report_delivered", False) if completed else False,
                    "next_action": (
                        "研究阶段已完成，请更新顶层 todo 并继续用户要求的后续工作。"
                        "如需 Word，加载 docx-craft，读取 report_files 中的正文，"
                        "只做排版转换、校验和交付，不重新研究或改写结论与引用。"
                        "根据 report_delivered 判断研究产物是否已发送；只交付用户需要的最终产物，避免重复发送。"
                        "如用户仅要 Word，不发送中间 HTML/Markdown。没有后续加工时由你决定报告交付。"
                        if completed else
                        "研究未成功，更新顶层 todo 并说明原因；不得继续文档转换、"
                        "虚报完成或自动重启研究。"
                    ),
                }
                ctx.inputs.tool_msg = ToolMessage(
                    content=json.dumps(message, ensure_ascii=False),
                    tool_call_id=history_id,
                )
                # Keep completed state for idempotent replay, including file paths.
                if completed:
                    states[workflow_id] = dict(state)
                    _save_states(ctx.session, states)
                return

            if payload.get("kind") == "completed":
                # 完成态回写：completed 结果不再以原始 JSON payload（含
                # state/revision/timing/token usage 等内部字段，由框架默认
                # 序列化成 tool_msg）裸入 LLM 历史，改为与 interaction/
                # stopped 同口径的短文案。旁路自恢复（用户答复交互卡后的
                # interrupt continuation）不重入 LLM 主循环，本次执行的
                # tool_msg 是完成态进入历史的唯一通道——若不显式改写，
                # 历史中该 tool_call_id 下最后一条 tool 消息会停留在暂停
                # 占位文案，后续轮模型误判任务未完成（实测事故：任务已
                # 完成，模型答"还在第一阶段暂停等待用户答复"）。payload
                # content 即完成摘要（报告名/章节结构/交付说明），短载荷
                # 同时避开部署版按体积拒收 llm_context 的守卫；前端交付
                # 不受影响——chat.tool_result 帧使用 tool_result 原始
                # payload（StreamEventRail），与 tool_msg 解耦。
                ctx.inputs.tool_msg = ToolMessage(
                    content=(
                        content.strip()
                        if isinstance(content, str) and content.strip()
                        else "DeepResearch 任务已完成，报告已交付。"
                    ),
                    tool_call_id=history_id,
                )

            if isinstance(content, str) and content.strip():
                # 不改写 tool_result：保留结构化信封（kind=completed +
                # workflow_llm_token_usage），使 StreamEventRail raw_output 与
                # interface_deep._extract_deepresearch_sdk_usage 能提取 SDK token
                # 用量（atomgit-bot 审查 Issue 4）。面向模型的精简文案落到 tool_msg。
                ctx.request_force_finish(
                    {"output": content.strip(), "result_type": "answer"}
                )
        finally:
            tool_call_id = _tool_call_id(ctx)
            tokens = ctx.extra.get(_TOKENS_KEY, {})
            token = tokens.pop(tool_call_id, None) if isinstance(tokens, dict) else None
            if not tokens:
                ctx.extra.pop(_TOKENS_KEY, None)
            reset_deepresearch_execution_context(token)


__all__ = [
    "DEEPRESEARCH_DELIVERY_INDEX_KEY",
    "DEEPRESEARCH_EXECUTION_ALIAS_KEY",
    "DEEPRESEARCH_EXECUTION_STATE_KEY",
    "DEEPRESEARCH_INTERACTION_PLACEHOLDER",
    "DeepResearchExecutionRail",
]
