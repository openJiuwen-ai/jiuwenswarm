# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Interrupt helpers for DeepAgent.

Provides utilities for converting interrupt payloads to frontend format
and building permission rails.
"""
from __future__ import annotations

import copy
import json
import re
from dataclasses import dataclass
from typing import Any, Callable

from jiuwenswarm.agents.harness.code.prompt.plan_approval import (
    build_plan_approval_actions,
)
from jiuwenswarm.agents.harness.code.rails.code_plan_approval_interrupt_rail import (
    build_plan_approval_options_from_message,
    extract_plan_approval_content,
    is_plan_approval_message,
    strip_inline_plan_approval_choices,
)
from jiuwenswarm.agents.harness.common.rails.todo_close_gate import todo_close_nudge_feedback
from jiuwenswarm.common.utils import logger
from jiuwenswarm.edition import is_enterprise

SKILL_EVOLUTION_APPROVAL_SCHEMA = "openjiuwen.skill_evolution_approval.v1"
EVOLUTION_INTERRUPT_SOURCE = "evolution_interrupt"
LEGACY_SKILL_EVOLUTION_APPROVAL_SOURCE = "skill_evolution_approval"
INTERRUPT_RESUME_SOURCES = frozenset({
    "permission_interrupt",
    "confirm_interrupt",
    "ask_user_interrupt",
    EVOLUTION_INTERRUPT_SOURCE,
})
EVOLUTION_INTERRUPT_METADATA_SOURCES = frozenset({
    EVOLUTION_INTERRUPT_SOURCE,
    LEGACY_SKILL_EVOLUTION_APPROVAL_SOURCE,
})
SKILL_EVOLUTION_APPROVAL_TOOL_KINDS = {
    "evolve_skill_experiences": "evolve",
    "simplify_skill_experiences": "simplify",
}

_HITL_SEQ_SUFFIX_RE = re.compile(r"^(?P<base>.+)#\d+$")


def strip_hitl_seq_suffix(request_id: str) -> str:
    """剥离 HITL 卡片序号后缀（``{call_id}#{n}``），恢复 harness 原始 tool_call id。

    同一外层调用内第 n 次中断（TIE 重写共用外层 call id 的顺序权限门 /
    ask_user 顺序多问卡）共用同一 base id。用于作答对齐与"base 当前代卡"
    判定；注意：权限账本去重 key 不做此归一化——``#{n}`` 是顺序门的不同
    代次（不同权限内容），归一化会把下一个合法门误判为重复（CR-1）。
    未命中后缀时原样返回（保留空白差异，id 对调用方仍是不透明串）。
    """
    if not isinstance(request_id, str):
        return request_id
    match = _HITL_SEQ_SUFFIX_RE.match(request_id.strip())
    if match and match.group("base").strip():
        return match.group("base").strip()
    return request_id


def is_interrupt_resume_source(source: Any) -> bool:
    """True for permission / confirm / ask_user HITL resume sources.

    Used to keep the active skill (and thus skill_envs injection) across
    security-guard HITL. Intentionally excludes skill-evolution sources.
    """
    text = str(source or "").strip()
    return text in {
        "permission_interrupt",
        "confirm_interrupt",
        "ask_user_interrupt",
    }


def has_interrupt_resume_payload(params: Any) -> bool:
    if not isinstance(params, dict):
        return False
    if not str(params.get("request_id") or "").strip():
        return False
    answers = params.get("answers")
    return isinstance(answers, list) and bool(answers)


def _has_active_skill_overlay(
    ctx: Any = None,
    scope_resolver: Callable[[Any], tuple[str, str] | None] | None = None,
) -> bool:
    """当前 Skill 授权上下文是否存在 ACTIVE Grant（owner_scopes allow 回落判定）。

    判定失败按存在处理（返回 True，强制回落 engine），不放宽权限。
    """
    try:
        from openjiuwen.harness.security.skill_authorization import (
            get_skill_authorization_context,
            get_skill_grant_store,
        )

        authz = get_skill_authorization_context()
        if authz is not None and authz.session_id and authz.agent_scope_id:
            scope = authz.session_id, authz.agent_scope_id
        else:
            scope = scope_resolver(ctx) if scope_resolver is not None and ctx is not None else None
        if scope is None:
            return False
        return get_skill_grant_store().get_active(*scope) is not None
    except Exception:  # noqa: BLE001 — 不确定时不允许绕过引擎
        logger.warning(
            "[InterruptHelpers] active Skill lookup failed; owner allow falls through to engine",
            exc_info=True,
        )
        return True


def is_interrupt_resume_payload(params: Any) -> bool:
    if not has_interrupt_resume_payload(params):
        return False
    source = str(params.get("source") or "").strip()
    if source in INTERRUPT_RESUME_SOURCES:
        return True
    if source != LEGACY_SKILL_EVOLUTION_APPROVAL_SOURCE:
        return False
    evolution_meta = params.get("evolution_meta")
    return (
        isinstance(evolution_meta, dict)
        and evolution_meta.get("approval_transport") == "interrupt"
    )


_SUBAGENT_PERMISSION_APPROVAL_TIMEOUT = 120.0

# Hosted cards need chat.ask_user_question rendering (web / OfficeClaw / TUI).
# ACP keeps native session/request_permission JSON-RPC — do not hijack it.
_HOSTED_PERMISSION_CHANNELS = frozenset({"web", "officeclaw", "tui"})

# agent_shield 引擎侧 always_on_components 的封闭组件名集（engine.py
# _COMPONENT_BY_NAME）；宿主侧只用于误配告警，真源在引擎。
_ALWAYS_ON_COMPONENT_NAMES = frozenset({
    "host_guard",
    "file_guard",
    "deletion_guard",
    "high_risk_command",
})

_DISABLED_FLOOR_DEFAULT = ["host_guard"]


def _normalize_disabled_always_on_floor(permission_config: dict[str, Any]) -> None:
    """disabled 时把 always_on_components 归一到底线白名单（S_17 N1）。

    构建期播种只存在于内存副本；_get_permissions_snapshot 的 effective 分支
    在 persist 合并等刷新点被重新消费（agent-core _persist_allow_always 以快
    照为 base_cfg 整体 update_config）——配置源缺键 / null / 非 list（误配
    标量）时若不在此归一，构建期播种的底线会被无键快照冲掉，host_guard 静默
    失效（检视意见 1）。显式 [] 是 list，不受影响，仍表示主动关闭底线。
    归一静默执行；误配告警由调用路径负责——主链在 build_permission_rail 内联
    等价告警，team member 路径经 _warn_always_on_floor_misconfig。入参须为
    deepcopy 副本，不得传入缓存共享引用。
    """
    if permission_config.get("enabled", False):
        return
    if isinstance(permission_config.get("always_on_components"), list):
        return
    permission_config["always_on_components"] = list(_DISABLED_FLOOR_DEFAULT)


def _warn_always_on_floor_misconfig(permission_config: dict[str, Any]) -> None:
    """disabled 底线白名单的误配告警（不改配置，播种归一归 _normalize）。

    引擎对未知组件名静默跳过（_resolve_always_on_components）、对非 list 静默
    置空——两类误配都会让底线无声收窄且无日志（team member 路径不经主链的
    build_permission_rail 内联告警，检视意见 F-4）。与引擎一致先 strip 归一，
    避免 " host_guard " 被误报而引擎实际接受。enabled=true 时与主链一致直接
    跳过——引擎全组件判定、不消费白名单，告警无意义且会误描述 fallback 行为。
    """
    if permission_config.get("enabled", False):
        return
    always_on = permission_config.get("always_on_components")
    if isinstance(always_on, list):
        unknown = [
            str(name)
            for name in always_on
            if str(name).strip() not in _ALWAYS_ON_COMPONENT_NAMES
        ]
        if unknown:
            logger.warning(
                "[InterruptHelpers] always_on_components contains unknown names %s "
                "(engine accepts: %s); unknown names are ignored by the engine",
                unknown,
                sorted(_ALWAYS_ON_COMPONENT_NAMES),
            )
    elif always_on is None:
        logger.info(
            "[InterruptHelpers] always_on_components missing in disabled "
            "permissions config; floor will be seeded template default ['host_guard']"
        )
    else:
        logger.warning(
            "[InterruptHelpers] always_on_components must be a list, got %s; "
            "floor will fall back to template default ['host_guard'] "
            "(engine would silently treat a scalar as empty)",
            type(always_on).__name__,
        )

# web / tui 直接展示后端 options；其余 hosted 通道使用自定义权限卡按钮文案。
_CUSTOM_OPTION_HINT_CHANNELS = _HOSTED_PERMISSION_CHANNELS - {"web", "tui"}

_HOSTED_ALLOW_ONCE_LABELS = frozenset({
    "本次允许",
    "允许",
    "Allow once",
    "allow_once",
    "allow-once",
})
_HOSTED_SESSION_REMEMBER_LABELS = frozenset({
    "本会话内允许",
    "会话内记住",
    "Session remember",
    "allow_always_session",
})
_HOSTED_REJECT_LABELS = frozenset({
    "拒绝",
    "Reject",
    "reject",
    "reject-once",
    "reject_once",
})


def _unwrap_session(session: Any) -> Any:
    return getattr(session, "_parent", session) if session is not None else None


def _session_id_of(session: Any) -> str | None:
    if session is None:
        return None
    for attr_name in ("get_session_id", "session_id"):
        attr = getattr(session, attr_name, None)
        try:
            value = attr() if callable(attr) else attr
        except Exception:
            value = None
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


def resolve_subagent_permission_parent_session(ctx: Any) -> Any | None:
    """Return parent session when ``ctx`` is a nested agent under an outer tool.

    Real trigger surface (not ``task_tool`` inheriting PermissionInterruptRail):
    a child agent that still mounts its own permission rail, with
    ``ctx.session`` id different from the parent session ContextVar bound by
    ``StreamEventRail`` for the outer tool call (OfficeClaw worker / nested
    agent). Same-session bindings must not take the hosted path.

    ``PermissionInterruptRail`` on the *same* agent as the outer tool still
    sees no foreign parent, so main-agent ASK stays on interrupt / ACP.
    """
    try:
        from jiuwenswarm.agents.harness.common.tools.subagent_executor.context_vars import (
            get_subagent_parent_session,
        )

        parent = get_subagent_parent_session()
    except Exception:  # noqa: BLE001
        logger.warning(
            "[InterruptHelpers] subagent parent session read failed",
            exc_info=True,
        )
        return None

    parent = _unwrap_session(parent)
    current = _unwrap_session(getattr(ctx, "session", None))
    if parent is None or current is None or parent is current:
        return None
    parent_sid = _session_id_of(parent)
    current_sid = _session_id_of(current)
    if parent_sid and current_sid and parent_sid == current_sid:
        return None
    if not callable(getattr(parent, "write_stream", None)):
        return None
    return parent


def _selected_option_labels(answer: Any) -> list[str]:
    labels: list[str] = []
    if isinstance(answer, list):
        for item in answer:
            labels.extend(_selected_option_labels(item))
        return labels
    if not isinstance(answer, dict):
        return labels
    selected = answer.get("selected_options")
    if isinstance(selected, list):
        for item in selected:
            text = str(item).strip()
            if text:
                labels.append(text)
    return labels


def parse_hosted_permission_answer(answer: Any) -> Any:
    """Map card answers to :class:`PermissionConfirmResponse` (or None if empty).

    Enterprise never persists permanent-remember to local config.yaml (same
    constraint as :func:`_default_interrupt_options`); those labels degrade to
    session auto_confirm only.
    """
    from openjiuwen.harness.security.models import PermissionConfirmResponse

    labels = _selected_option_labels(answer)
    if not labels:
        return None
    if any(label in _HOSTED_REJECT_LABELS for label in labels):
        return PermissionConfirmResponse(
            approved=False,
            auto_confirm=False,
            persist_allow=False,
            feedback="[PERMISSION_REJECTED] User rejected the request.",
        )
    if any(label in _PERMANENT_REMEMBER_LABELS for label in labels):
        # 企业版：永久标签降级为本会话内允许，不写本地 config。
        persist = not is_enterprise()
        return PermissionConfirmResponse(
            approved=True,
            auto_confirm=True,
            persist_allow=persist,
            feedback="",
        )
    if any(label in _HOSTED_SESSION_REMEMBER_LABELS for label in labels):
        return PermissionConfirmResponse(
            approved=True,
            auto_confirm=True,
            persist_allow=False,
            feedback="",
        )
    if any(label in _HOSTED_ALLOW_ONCE_LABELS for label in labels):
        return PermissionConfirmResponse(
            approved=True,
            auto_confirm=False,
            persist_allow=False,
            feedback="",
        )
    return None


_HEADLINE_ACTION_MAX = 60
_HEADLINE_GOAL_MAX = 80

# 这些工具的审批卡由专用 rail 产出语义完整的定制文案（skill_turbo 的
# 工具清单统一授权卡），通用意图标题叠上去只会破坏其定制语义（下游 BFF
# 以首行文案识别品牌卡），一律豁免。
_INTENT_HEADLINE_EXEMPT_TOOLS = frozenset({"skill_acceleration_exec"})


def _permission_headline_plain(text: str, max_len: int) -> str:
    """标题块专用纯文本：单行、无 markdown 结构符、有长度上限。

    action / call_goal 是模型或参数可控文本，直接置顶会在真实声明行上方
    伪造结构（如换行 + ``**工具 …**`` 假声明、``「」`` 配对被打断）；这里
    折叠空白为单行、内容中的 ``「」`` 换成 ``【】`` 保证模板配对不被打断、
    剔除 markdown 控制符并截断（与子代理审批卡防膨胀思路一致）。
    """
    collapsed = " ".join(str(text or "").split())
    collapsed = collapsed.replace("「", "【").replace("」", "】")
    collapsed = re.sub(r"[*`_\[\]]", "", collapsed)
    if len(collapsed) > max_len:
        return collapsed[:max_len] + "…"
    return collapsed


def _permission_headline_code_span(text: str) -> str:
    """反引号代码段专用清洗：折叠为单行、剔除反引号，其余原样。

    工具名与 action/call_goal 同属模型可控文本，但它落入 `` `…` `` 代码段：
    换行会伪造行结构、反引号会提前终止代码段，须清洗；``_`` 等在代码段内
    原样渲染且是真实工具名的合法字符（如 ``mcp__server__tool``），不做
    ``_permission_headline_plain`` 式全量清洗以免改写工具名。
    """
    collapsed = " ".join(str(text or "").split()).replace("`", "")
    if len(collapsed) > _HEADLINE_ACTION_MAX:
        return collapsed[:_HEADLINE_ACTION_MAX] + "…"
    return collapsed


def build_permission_intent_headline(tool_name: str, tool_args: Any) -> str:
    """权限审批卡的意图标题：L1 规则动作短语 + L2 call_goal（模型自述目标）。

    组出形如 ``**是否允许「写入 report.md」？**\\n\\n模型说明（仅供参考）：生成周报``
    的标题块；动作短语与 call_goal 均不可得时返回空串，调用方保持原文案不变。
    ``_INTENT_HEADLINE_EXEMPT_TOOLS`` 内的工具（skill_turbo 统一审批等定制卡）
    同样返回空串。仅做展示增强：审批目标本身（工具声明行与参数区）始终保留，
    意图不可替代具体操作（模型自述可能被提示词注入包装，用户须能核对原始参数；
    故 call_goal 以「模型说明」弱措辞呈现，且 action/call_goal 均经
    ``_permission_headline_plain`` 清洗、兜底分支的工具名经
    ``_permission_headline_code_span`` 清洗，标题块内不得出现伪造的声明结构）。
    """
    name = (tool_name or "").strip()
    if not name or name in _INTENT_HEADLINE_EXEMPT_TOOLS:
        return ""
    from jiuwenswarm.common.tool_display import (
        build_tool_display_name,
        extract_call_goal,
    )

    call_goal, cleaned_args = extract_call_goal(tool_args)
    goal = _permission_headline_plain(call_goal, _HEADLINE_GOAL_MAX)
    action = _permission_headline_plain(
        build_tool_display_name(name, cleaned_args), _HEADLINE_ACTION_MAX
    )
    if action:
        title = f"**是否允许「{action}」？**"
    elif goal:
        name_plain = _permission_headline_code_span(name)
        if not name_plain:
            return ""
        title = f"**是否允许执行 `{name_plain}`？**"
    else:
        return ""
    parts = [title]
    if goal:
        parts.append(f"模型说明（仅供参考）：{goal}")
    return "\n\n".join(parts)


# 跨仓库契约：以下两常量与 agent-core ``tool_security_rail._build_message`` 的
# 输出文案逐字符耦合（「匹配规则：`{rule}`」行与「请确认是否允许该操作。」句）。
# 上游文案演化时此处静默失效——仅表现为对应行/句保留在卡片上，无功能破坏；
# 变更 agent-core 文案时需同步此处与测试夹具 ``_tool_permission_message``。
# 规则行匹配到行尾（``[^\n]*``）而非配对反引号：shell_subcommands 聚合规则
# 内嵌模型可控的命令文本、可携带反引号，配对匹配会失配或只截掉半行。
_PERMISSION_RULE_LINE_RE = re.compile(r"\n\n匹配规则：[^\n]*")
_PERMISSION_CONFIRM_SENTENCE = "请确认是否允许该操作。\n\n"


def apply_permission_intent(message: str, tool_name: str, tool_args: Any) -> str:
    """主 Agent 权限卡 question 头部加入意图标题，并移除内部「匹配规则」行。

    只做前置与删减：不改动「**工具 `X` 需要授权才能执行**」声明行与参数区
    （TUI ``PERMISSION_TOOL_RE`` / 前端 ``approvalPresentation`` 的既有解析依赖
    它们）。无意图可展示时仅移除「匹配规则」行。
    """
    headline = build_permission_intent_headline(tool_name, tool_args)
    cleaned = _PERMISSION_RULE_LINE_RE.sub("", message)
    if headline:
        cleaned = cleaned.replace(_PERMISSION_CONFIRM_SENTENCE, "", 1)
        cleaned = f"{headline}\n\n{cleaned}"
    return cleaned


def _format_hosted_permission_question(
    *,
    tool_name: str,
    tool_args: Any,
    reason: str,
    agent_scope_id: str,
) -> str:
    from jiuwenswarm.agents.harness.common.rails.subagent_permission_rail import (
        _format_tool_args_preview,
    )

    parts = []
    headline = build_permission_intent_headline(tool_name, tool_args)
    if headline:
        parts += [headline, "\n\n"]
    parts += [
        f"**工具 `{tool_name}` 需要授权才能执行**\n\n",
        f"> 发起方：子 Agent `{agent_scope_id}`",
        "\n\n**关键参数或命令：**\n\n",
        _format_tool_args_preview(tool_name, tool_args),
    ]
    if reason:
        parts.append(f"\n\n**权限原因：** {reason}")
    return "".join(parts)


async def request_subagent_hosted_permission_confirmation(
    req: Any,
    *,
    parent_session: Any,
    timeout: float = _SUBAGENT_PERMISSION_APPROVAL_TIMEOUT,
) -> Any:
    """Await parent-session card approval; never returns ``"interrupt"``."""
    from openjiuwen.harness.security.models import PermissionConfirmResponse
    from openjiuwen.harness.security.skill_authorization import (
        SubagentApprovalKind,
        get_subagent_approval_registry,
    )
    from openjiuwen.harness.security.skill_authorization.subagent_approval_registry import (
        SubagentApprovalCancelled,
        SubagentApprovalCapacityError,
        SubagentApprovalTimeout,
    )

    from jiuwenswarm.agents.harness.common.rails.subagent_skill_authorization_rail import (
        build_context_expiry_sender,
        emit_subagent_approval,
    )
    from jiuwenswarm.openjiuwen_streaming_tool_patch import (
        streaming_tool_wait_timeout_paused,
    )

    tool_call = req.tool_call
    tool_name = str(getattr(tool_call, "name", "") or "").strip()
    tool_call_id = str(
        getattr(tool_call, "id", "") or f"permission_{tool_name or 'tool'}"
    ).strip()
    agent_scope_id = _session_id_of(getattr(req.ctx, "session", None))
    parent_session_id = _session_id_of(parent_session)
    if not agent_scope_id or not parent_session_id or not tool_call_id:
        logger.warning(
            "[InterruptHelpers] subagent hosted permission missing ids "
            "parent=%s scope=%s tool_call=%s",
            parent_session_id,
            agent_scope_id,
            tool_call_id,
        )
        return None

    raw_args = getattr(tool_call, "arguments", None) if tool_call is not None else None
    if isinstance(raw_args, str):
        try:
            tool_args = json.loads(raw_args) if raw_args.strip() else {}
        except (TypeError, ValueError):
            tool_args = {"_raw": raw_args}
    elif isinstance(raw_args, dict):
        tool_args = raw_args
    else:
        tool_args = {}

    # TaskTool-created subagent sessions do not inherit parent state
    # (ability_manager's copy only covers AgentCard abilities), so apply the
    # parent session's remembered permission here, before any card is sent.
    if _parent_session_remembers_permission(parent_session, req):
        return PermissionConfirmResponse(
            approved=True,
            auto_confirm=True,
            persist_allow=False,
            feedback="",
        )

    reason = str(getattr(getattr(req, "result", None), "reason", None) or "").strip()
    question = _format_hosted_permission_question(
        tool_name=tool_name,
        tool_args=tool_args,
        reason=reason or "Operation requires approval",
        agent_scope_id=agent_scope_id,
    )
    # Session remember is written to the child rail session and, for hosted
    # approvals, mirrored to the parent session; the hosted entry reads it back
    # so later subagent delegations are auto-approved (S_16 N2a).
    options = []
    for opt in _default_interrupt_options():
        item = dict(opt)
        if item.get("label") in _HOSTED_SESSION_REMEMBER_LABELS:
            item["description"] = "本会话内自动放行同类操作（含后续子 Agent 委托）"
        options.append(item)

    async def _send(request: Any) -> None:
        await emit_subagent_approval(
            parent_session,
            request,
            header=f"权限审批: {tool_name}",
            question=question,
            options=options,
        )

    try:
        async with streaming_tool_wait_timeout_paused():
            answer = await get_subagent_approval_registry().request(
                kind=SubagentApprovalKind.TOOL_PERMISSION,
                session_id=parent_session_id,
                agent_scope_id=agent_scope_id,
                tool_call_id=tool_call_id,
                payload={
                    "tool_name": tool_name,
                    "tool_args": tool_args,
                    "reason": reason or "Operation requires approval",
                    "auto_confirm_key": getattr(req, "auto_confirm_key", "") or "",
                },
                sender=_send,
                expiry_sender=build_context_expiry_sender(),
                timeout=timeout,
            )
    except SubagentApprovalTimeout:
        logger.warning(
            "[InterruptHelpers] subagent hosted permission timeout "
            "session=%s scope=%s tool=%s",
            parent_session_id,
            agent_scope_id,
            tool_name,
        )
        return PermissionConfirmResponse(
            approved=False,
            auto_confirm=False,
            system_denial=True,
            feedback="[PERMISSION_DENIED] 子 Agent 权限审批超时",
        )
    except (SubagentApprovalCancelled, SubagentApprovalCapacityError) as exc:
        logger.warning(
            "[InterruptHelpers] subagent hosted permission cancelled/capacity "
            "session=%s scope=%s tool=%s error=%s",
            parent_session_id,
            agent_scope_id,
            tool_name,
            exc,
        )
        return PermissionConfirmResponse(
            approved=False,
            auto_confirm=False,
            system_denial=True,
            feedback="[PERMISSION_DENIED] 子 Agent 权限审批已取消或请求过多",
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning(
            "[InterruptHelpers] subagent hosted permission failed: %s",
            exc,
            exc_info=True,
        )
        return None

    parsed = parse_hosted_permission_answer(answer)
    if parsed is not None:
        _remember_hosted_permission_on_parent(parent_session, req, answer, parsed)
        return parsed
    return PermissionConfirmResponse(
        approved=False,
        system_denial=True,
        auto_confirm=False,
        feedback="[PERMISSION_REJECTED] User rejected the request.",
    )


def _parent_session_remembers_permission(parent_session: Any, req: Any) -> bool:
    """Hosted 发卡前读取父会话会话记忆；命中则跳过卡片与注册表。"""
    key = str(getattr(req, "auto_confirm_key", "") or "").strip()
    if not key or parent_session is None:
        return False
    try:
        from openjiuwen.core.single_agent.interrupt.state import INTERRUPT_AUTO_CONFIRM_KEY

        config = parent_session.get_state(INTERRUPT_AUTO_CONFIRM_KEY) or {}
        return isinstance(config, dict) and bool(config.get(key))
    except Exception:  # noqa: BLE001 — 读取失败回落发卡
        logger.warning(
            "[InterruptHelpers] parent auto_confirm read failed key=%s",
            key,
            exc_info=True,
        )
        return False


def _remember_hosted_permission_on_parent(
    parent_session: Any,
    req: Any,
    answer: Any,
    parsed: Any,
) -> None:
    """把「本会话内允许」写回父会话，跨子 Agent 委托生效。

    子 Agent 的 auto_confirm 只会写进本委托新建的子 session（子 session 按
    ``<session>:<tool_call_id>`` 创建，每次委托都是新的），下一张卡仍会重问。
    TaskTool 创建的子会话不会继承父会话 state（ability_manager 的父→子复制
    只覆盖 AgentCard 能力分支），因此 hosted 入口在发卡前读取父会话的
    auto_confirm_key，命中时直接放行。把同一个 key 记到父会话，才能让会话记忆
    真正覆盖后续委托。

    只回写 ``persist_allow=False`` 的 session 记忆（含企业版降级为 session 的
    「永久记住」）；``persist_allow=True`` 的磁盘规则由 PermissionEngine 加载并
    热同步，按 agent-core ``_should_store_auto_confirm`` 的 ``not persisted``
    语义不重复登记，避免用户删除磁盘规则后本会话内仍静默放行。写失败不影响
    本次应答。

    已知取舍：``persist_allow=True`` 一律不回写父会话。若落盘失败，agent-core
    会按 N9 只在子会话记录 auto_confirm；下一次子代理委托仍会重新弹卡
    （fail-safe，多问一次而非静默放行）。
    """
    if not getattr(parsed, "auto_confirm", False):
        return
    if getattr(parsed, "persist_allow", False):
        return
    labels = _selected_option_labels(answer)
    # Defensive: parse_hosted_permission_answer already implies one of these
    # labels when auto_confirm is True, but keep the guard so a future parser
    # change cannot silently widen the session-memory scope.
    if not any(
        label in _HOSTED_SESSION_REMEMBER_LABELS or label in _PERMANENT_REMEMBER_LABELS
        for label in labels
    ):
        return
    key = str(getattr(req, "auto_confirm_key", "") or "").strip()
    if not key or parent_session is None:
        return
    try:
        from openjiuwen.core.single_agent.interrupt.state import INTERRUPT_AUTO_CONFIRM_KEY

        config = parent_session.get_state(INTERRUPT_AUTO_CONFIRM_KEY) or {}
        if not isinstance(config, dict):
            config = {}
        config[key] = True
        parent_session.update_state({INTERRUPT_AUTO_CONFIRM_KEY: config})
        logger.info(
            "[InterruptHelpers] hosted permission remembered on parent session key=%s",
            key,
        )
    except Exception:  # noqa: BLE001 — 记住失败不阻断本次授权
        logger.warning(
            "[InterruptHelpers] hosted permission remember on parent failed key=%s",
            key,
            exc_info=True,
        )


@dataclass
class PermissionRailBuildOptions:
    """Optional inputs for ``build_permission_rail``."""

    llm: Any = None
    model_name: str | None = None
    permission_config: dict[str, Any] | None = None
    resolve_workspace_dir: Any | None = None
    persist_target_agent_id_provider: Any | None = None
    rail_factory: Callable[..., Any] | None = None
    # 租户会话根由所属适配器提供；宿主回调优先使用该可信根，不依赖工具
    # 协程是否继承 ContextVar。rail 跨请求复用，不在闭包中固化会话身份。
    resolve_sessions_dir: Any | None = None
    # Identity dims for resolve_permission_key (enterprise triad; personal unused).
    group_id: str | None = None
    bot_id: str | None = None
    user_id: str | None = None


def build_permission_rail(
    config: dict[str, Any],
    options: PermissionRailBuildOptions | None = None,
) -> Any | None:
    """Build openjiuwen PermissionInterruptRail for tool permission checks.

    Single factory for Deep/Code/Flash adapters and Team swarm members.
    Built regardless of ``enabled``: the total switch is decided by the
    agent_shield engine — when ``enabled`` is false only the components
    listed in ``always_on_components`` (yaml template default
    ``["host_guard"]``) still judge, everything else is allowed. Returns
    ``None`` only when construction fails (warning + None — same fail-open
    assembly as pre-security-migration).

    Args:
        config: Agent config dict containing permissions section
        options: Optional LLM / permission-body / workspace persist inputs.

    Returns:
        PermissionInterruptRail instance, or None if create failed.
    """
    opts = options or PermissionRailBuildOptions()
    llm = opts.llm
    model_name = opts.model_name
    permission_config = opts.permission_config
    resolve_workspace_dir = opts.resolve_workspace_dir
    resolve_sessions_dir = opts.resolve_sessions_dir
    persist_target_agent_id_provider = opts.persist_target_agent_id_provider
    from openjiuwen.harness.rails.security.tool_security_rail import PermissionInterruptRail
    from openjiuwen.harness.security.host import (
        PermissionConfirmationRequest,
        PermissionSceneHookInput,
        ToolPermissionHost,
    )
    from openjiuwen.harness.security.models import PermissionConfirmResponse

    from jiuwenswarm.agents.harness.common.rails.permissions.tool_permission_context import (
        TOOL_PERMISSION_CHANNEL_ID,
    )
    from jiuwenswarm.common.e2a.acp.acp_tool_updates import build_acp_tool_descriptor
    from jiuwenswarm.common.utils import get_config_file, get_workspace_dir
    from jiuwenswarm.agents.harness.common.rails.permissions.config_loader import (
        get_effective_permissions_config,
        merge_session_permissions_overlay,
    )

    if isinstance(permission_config, dict):
        # Agent 模板 body：企业版仍叠加当前会话 overlay（若有）。
        permission_config = (
            merge_session_permissions_overlay(permission_config)
            if is_enterprise()
            else copy.deepcopy(permission_config)
        )
        config_source = "agent_template"
    else:
        permission_config = get_effective_permissions_config()
        config_source = "effective"
    logger.info(
        "[InterruptHelpers] build_permission_rail called: enabled=%s source=%s",
        permission_config.get("enabled", False),
        config_source,
    )

    if not permission_config.get("enabled", False):
        # 【设计契约，勿改回短路】总开关裁决下沉 agent_shield 引擎（S_17 N1）：
        # enabled=false 时必须照常构建 rail 并发布 enabled:false +
        # always_on_components，由引擎对白名单内组件（模板默认 host_guard）
        # 继续判定、其余放行。禁止在此恢复"disabled 直接 return None"的旧短路——
        # 那会让 security 完全不参与判定，hostguard（拦杀宿主进程等）随总开关
        # 一起失效（历史缺陷，见 F_02）。宿主只负责透传配置，不做安全裁决。
        # 误配告警与 team member 路径同源（检视意见 3）：未知名 / 非 list / 缺键
        # 三段逻辑只在 _warn_always_on_floor_misconfig 维护一份。
        _warn_always_on_floor_misconfig(permission_config)
        if not isinstance(permission_config.get("always_on_components"), list):
            # 【误配兜底（检视意见2）】缺键 / null / 非 list（YAML 误写成标量，
            # 如少一个 "-"）统一回落模板默认 ["host_guard"]：引擎对非 list 会
            # 静默置空，一个字符级误配就会重新打开"关审批即失守卫"缺口，且与
            # 缺键分支的失效方向相反（缺键=兜底开启）。显式 [] 是 list，不走此
            # 分支，仍表示主动关闭底线。
            permission_config["always_on_components"] = ["host_guard"]
        logger.info(
            "[InterruptHelpers] Permission system disabled; rail still built "
            "(engine decides; always_on_components=%s)",
            permission_config.get("always_on_components"),
        )

    # 权限 rail 一律注册转发类 meta-tool 展开契约（幂等，disabled 也注册——
    # always_on 白名单组件的判定同样需要展开到内层真实调用）：invoke_tool 等转发
    # 器的外层判定展开到内层真实调用，堵住外层 defaults 放行携带内层命令穿透
    # 的绕过路径（issue #6499）。S_17 装配点契约的一部分。
    # 注册（含 agent_shield 依赖漂移导致的 ImportError）不冒泡——按 fail-open
    # 装配契约（S_17 铁律 34，与 docstring「构造失败 warning + None」同一语义）
    # 告警并降级为仅外层判定，权限 rail 照常构建；注册动作不在此处让 agent
    # 装配整体失败。import 一并纳入保护：符号缺失时等价注册失败，而非函数顶部
    # 未保护的 ImportError（正是 CI 旧 pin 下的崩溃形态）。
    try:
        from jiuwenswarm.agents.harness.common.rails.permissions.permission_runtime import (
            install_meta_tool_expanders,
        )

        install_meta_tool_expanders()
    except Exception:
        logger.warning(
            "[InterruptHelpers] meta-tool expander registration failed; "
            "forwarded tools fall back to outer-name-only judgment",
            exc_info=True,
        )

    def _collect_optional_tool_tags(cfg: dict[str, Any]) -> list[str]:
        # openjiuwen PermissionInterruptRail 会拦截所有工具；
        # 这里的 tool_names 仅作为标签展示/日志辅助（尽量覆盖 tools + rules 声明）。
        names: set[str] = set()
        tools_cfg = cfg.get("tools") or {}
        if isinstance(tools_cfg, dict):
            for k in tools_cfg.keys():
                label = str(k).strip()
                if label:
                    names.add(label)
        rules = cfg.get("rules") or []
        if isinstance(rules, list):
            for entry in rules:
                if not isinstance(entry, dict):
                    continue
                raw_tools = entry.get("tools")
                if raw_tools is None:
                    continue
                if isinstance(raw_tools, str):
                    raw_tools = [raw_tools]
                if isinstance(raw_tools, list):
                    for item in raw_tools:
                        if isinstance(item, str) and item.strip():
                            names.add(item.strip())
        return sorted(names)

    tool_names = _collect_optional_tool_tags(permission_config)
    logger.info(
        "[InterruptHelpers] tools_config keys: %s, rail tool_names (with rules): %s",
        list((permission_config.get("tools") or {}).keys()),
        tool_names,
    )
    logger.info(
        "[InterruptHelpers] Building PermissionInterruptRail with tool_names=%s llm=%s model_name=%s",
        tool_names, llm is not None, model_name,
    )
    try:
        # Filled after the rail is constructed so persist (1B) can call update_config.
        rail_box: dict[str, Any] = {}

        def _persist_allow_rule(permissions: dict[str, Any]) -> bool:
            """Persist merged `permissions` then refresh the rail (1B).

            openjiuwen PermissionInterruptRail calls this when user selects "always allow".

            Mutate only approval_overrides / file_guard / external_directory on the
            persist target body (yaml ``agents[id]`` when hit, else global). Do not
            replace the entire on-disk section — that would recreate deleted tools
            or drop the ``agents`` table.  On success call ``rail.update_config``.
            """
            try:
                from jiuwenswarm.agents.harness.common.rails.permissions.config_loader import (
                    persist_permissions_mutate, get_permissions_session_id,
                    setup_permissions_agent_base, reset_permissions_agent_base,
                )

                rail = rail_box.get("rail")
                if rail is None:
                    logger.warning("[InterruptHelpers] persist failed: permission rail missing")
                    return False
                sid = get_permissions_session_id() if is_enterprise() else None
                if is_enterprise() and not sid:
                    logger.warning(
                        "[InterruptHelpers] persist failed: missing session key=%s session=%s",
                        rail.permission_key, sid,
                    )
                    return False

                tools_delta = {}
                base = None
                if is_enterprise():
                    from agent_shield.tool_permission import get_permission_manager

                    # This is a configuration write, not a tool decision. Bind
                    # this owner's baseline; supervisor tasks may lack agent-base context.
                    base = copy.deepcopy(dict(get_permission_manager().get_config(rail.permission_key)))
                    before = merge_session_permissions_overlay(base, session_id=sid)
                    before_tools = before.get("tools") or {}
                    tools_delta = {name: value for name, value in (permissions.get("tools") or {}).items()
                                   if before_tools.get(name) != value}

                persist_target = None
                if callable(persist_target_agent_id_provider):
                    persist_target = persist_target_agent_id_provider()

                def mutate(perms: dict[str, Any]) -> None:
                    if tools_delta:
                        perms.setdefault("tools", {}).update(copy.deepcopy(tools_delta))
                    overrides_new = permissions.get("approval_overrides")
                    if overrides_new is not None:
                        perms["approval_overrides"] = copy.deepcopy(overrides_new)
                    fg_new = permissions.get("file_guard")
                    if fg_new is not None:
                        perms["file_guard"] = copy.deepcopy(fg_new)
                    ext_dir_new = permissions.get("external_directory")
                    if ext_dir_new is not None:
                        perms["external_directory"] = copy.deepcopy(ext_dir_new)

                if is_enterprise():
                    token = setup_permissions_agent_base(base)
                    try:
                        effective = persist_permissions_mutate(
                            mutate, session_id=sid, persist_scope="session", source="persist_allow_rule",
                        )
                    finally:
                        reset_permissions_agent_base(token)
                    # 会话级记住只留内存 overlay，不再 publish / 热更 Manager。
                    _ = effective
                else:
                    persist_permissions_mutate(
                        mutate, persist_scope="base", persist_target_agent_id=persist_target,
                        source="persist_allow_rule",
                    )
                    from jiuwenswarm.agents.harness.common.rails.permissions.permission_runtime import (
                        update_permission_config,
                    )

                    update_permission_config(rail, permissions)
                return True
            except Exception as exc:
                logger.warning("[InterruptHelpers] persist_allow_rule failed: %s", exc)
                return False

        def _resolve_session_id(ctx: Any) -> str | None:
            session = getattr(ctx, "session", None)
            if session is None:
                return None
            for attr_name in ("get_session_id", "session_id"):
                attr = getattr(session, attr_name, None)
                try:
                    value = attr() if callable(attr) else attr
                except Exception:
                    value = None
                if isinstance(value, str) and value.strip():
                    return value.strip()
            return None

        async def _request_permission_confirmation(
            req: PermissionConfirmationRequest,
        ) -> PermissionConfirmResponse | str | None:
            channel = (TOOL_PERMISSION_CHANNEL_ID.get() or "web").strip() or "web"
            parent_session = resolve_subagent_permission_parent_session(req.ctx)
            # 企业定时任务无人值守：与 full_access 共用常规基线豁免；
            # 红线不等待审批卡，直接非交互拒绝。子 Agent 可能绑定自己的
            # session，需先取可信父会话身份，避免无人值守分支被父卡抢占。
            session_id = _resolve_session_id(req.ctx) if is_enterprise() else None
            if is_enterprise() and parent_session is not None:
                parent_sid = _session_id_of(parent_session)
                if parent_sid and parent_sid.startswith("cron_"):
                    session_id = parent_sid
            if session_id:
                from jiuwenswarm.agents.harness.common.rails.permissions.config_loader import (
                    get_session_authorization_mode,
                )
                from jiuwenswarm.agents.harness.common.rails.permissions.permission_runtime import (
                    is_routine_session_ask,
                    reject_unattended_ask,
                )

                unattended = session_id.startswith("cron_")
                if resolve_sessions_dir is not None:
                    # 工具子协程可能未继承 ContextVar，不能据此回落默认租户。
                    full_access = get_session_authorization_mode(
                        session_id, sessions_root=resolve_sessions_dir()
                    ) == "full_access"
                else:
                    full_access = get_session_authorization_mode(session_id) == "full_access"
                if unattended or full_access:
                    result = getattr(req, "result", None)
                    tool_call = getattr(req, "tool_call", None)
                    tool_name = str(getattr(tool_call, "name", "") or "").strip()
                    if is_routine_session_ask(result, tool_name):
                        return PermissionConfirmResponse(
                            approved=True,
                            auto_confirm=False,
                            persist_allow=False,
                            feedback="",
                        )
                    if unattended:
                        reject_unattended_ask(
                            session_id=session_id,
                            tool_name=tool_name,
                            tool_args=getattr(tool_call, "arguments", None),
                            result=result,
                            audit_logger=logger,
                        )
                        return None

            # Hosted parent-card path: nested agent with own rail + different
            # session id (e.g. OfficeClaw worker). Only channels that render
            # chat.ask_user_question — never hijack ACP JSON-RPC.
            if (
                parent_session is not None
                and channel in _HOSTED_PERMISSION_CHANNELS
            ):
                return await request_subagent_hosted_permission_confirmation(
                    req,
                    parent_session=parent_session,
                )

            # 企业定时任务无人值守：运行期间无人应答审批卡，照常返回 "interrupt"
            # 会让首个需要确认的工具把任务永久挂起（客户现场痛点）。命中 ASK 时
            # 不弹卡、不挂起，直接以非交互方式拒绝（返回 None → rail 带原因拒绝
            # 工具调用），并记录审计日志供调度器与用户排查。判定与仓库既有
            # ``cron_`` 前缀会话识别（agent_manager._is_cron_session_request）同源。
            if is_enterprise():
                unattended_session = _resolve_session_id(req.ctx)
                if unattended_session and unattended_session.startswith("cron_"):
                    _tool_name = str(getattr(getattr(req, "tool_call", None), "name", "") or "")
                    _result = getattr(req, "result", None)
                    _args = getattr(getattr(req, "tool_call", None), "arguments", None)
                    try:
                        _cmd_summary = json.dumps(_args, ensure_ascii=False)[:200] if _args is not None else ""
                    except Exception:  # noqa: BLE001
                        _cmd_summary = "<unserializable>"
                    logger.warning(
                        "[permission.unattended.reject] session_id=%s tool=%s matched_rule=%s "
                        "reason=%s args=%s",
                        unattended_session,
                        _tool_name,
                        getattr(_result, "matched_rule", None),
                        getattr(_result, "reason", None),
                        _cmd_summary,
                    )
                    return None

            if channel != "acp":
                return "interrupt"

            session_id = _resolve_session_id(req.ctx)
            if not session_id:
                return None

            from jiuwenswarm.agents.harness.common.tools.acp_output_tools import get_acp_output_manager

            tool_call = req.tool_call
            tool_name = getattr(tool_call, "name", "") if tool_call is not None else ""
            tool_args_raw = getattr(tool_call, "arguments", None) if tool_call is not None else None
            tool_call_id = str(getattr(tool_call, "id", "") or f"permission_{tool_name or 'tool'}").strip()
            descriptor = build_acp_tool_descriptor(
                tool_name,
                tool_args_raw,
                tool_call_id=tool_call_id,
                status="pending",
                kind="other",
            )
            title = str(descriptor.get("title") or f"Approve `{tool_name}`")
            if getattr(req.result, "reason", None):
                title = f"{title}: {req.result.reason}"

            request_params: dict[str, Any] = {
                "toolCall": {
                    **descriptor,
                    "title": title,
                },
                "options": [
                    {"optionId": "allow-once", "name": "Allow once", "kind": "allow_once"},
                    {"optionId": "allow-always", "name": "Always allow", "kind": "allow_always"},
                    {"optionId": "reject-once", "name": "Reject", "kind": "reject_once"},
                ],
            }

            try:
                # ACP permission HITL must not consume StreamingToolExecutor.wait_all budget.
                from jiuwenswarm.openjiuwen_streaming_tool_patch import (
                    streaming_tool_wait_timeout_paused,
                )

                async with streaming_tool_wait_timeout_paused():
                    response = await get_acp_output_manager().send_jsonrpc_request(
                        "session/request_permission",
                        request_params,
                        session_id=session_id,
                    )
            except Exception as exc:
                logger.warning("[InterruptHelpers] ACP permission request failed: %s", exc)
                return None

            if not isinstance(response, dict):
                return None
            if isinstance(response.get("error"), dict):
                message = str(response["error"].get("message") or "Permission request failed")
                return PermissionConfirmResponse(
                    approved=False,
                    auto_confirm=False,
                    system_denial=True,
                    feedback=f"[PERMISSION_DENIED] {message}",
                )

            result_payload = response.get("result") if isinstance(response.get("result"), dict) else {}
            outcome = result_payload.get("outcome") if isinstance(result_payload.get("outcome"), dict) else {}
            outcome_kind = str(outcome.get("outcome") or "").strip().lower()
            option_id = str(outcome.get("optionId") or "").strip().lower()

            if outcome_kind == "selected":
                if option_id == "allow-once":
                    return PermissionConfirmResponse(approved=True, auto_confirm=False, feedback="")
                if option_id == "allow-always":
                    return PermissionConfirmResponse(approved=True, auto_confirm=True, feedback="")
                return PermissionConfirmResponse(
                    approved=False,
                    auto_confirm=False,
                    system_denial=option_id not in _HOSTED_REJECT_LABELS,
                    feedback="[PERMISSION_REJECTED] User rejected the request.",
                )

            if outcome_kind == "cancelled":
                return PermissionConfirmResponse(
                    approved=False,
                    auto_confirm=False,
                    system_denial=True,
                    feedback="[PERMISSION_REJECTED] Permission request was cancelled.",
                )
            return None

        async def _permission_scene_hook(
            inp: PermissionSceneHookInput,
        ) -> tuple[str, ...] | None:
            if inp.normalized_tool_name == "todo_modify":
                nudge_result = todo_close_nudge_feedback(inp.ctx)
                if nudge_result is not None:
                    # 内部续跑提示没有待办写操作，直接拒绝工具体并带回提示。
                    return ("reject", nudge_result)

            from jiuwenswarm.agents.harness.common.rails.permissions.owner_scopes import (
                TOOL_PERMISSION_CONTEXT,
                check_avatar_permission,
                _resolve_owner_scope_level,
            )

            perm_ctx = TOOL_PERMISSION_CONTEXT.get()

            # issue #1976: ask_user has its own dedicated interrupt rail. The
            # permission rail intercepts *every* tool, so on resume it grabs the
            # ask_user answer (keyed by tool_call_id) as its own user_input,
            # fails to parse it as a ConfirmPayload, and re-raises a permission
            # interrupt that swallows the answer — the option card then re-pops
            # forever. Bypass the permission rail for ask_user so the ask_user
            # rail's answer reaches the model. The digital-avatar scene below
            # intentionally blocks interactive tools, so exclude it here.
            if inp.normalized_tool_name == "ask_user" and (
                perm_ctx is None
                or getattr(perm_ctx, "scene", None) != "group_digital_avatar"
            ):
                return ("approve",)

            # deepresearch_execute owns a sequence of native AskUser
            # interruptions under one outer tool call.  Once its initial tool
            # permission has been decided, structured card answers must reach
            # DeepResearchExecutionRail instead of being parsed again as a
            # ConfirmPayload by the permission rail.  Keep first-pass and
            # explicit permission responses on the normal permission path.
            workflow_input = inp.user_input
            is_deepresearch_workflow = (
                inp.normalized_tool_name == "deepresearch_execute"
                and isinstance(workflow_input, dict)
            )
            if is_deepresearch_workflow:
                status = workflow_input.get("status")
                if status in {
                    "answered",
                    "skipped",
                    "cancelled",
                    "error",
                } and isinstance(workflow_input.get("answers"), list):
                    return ("approve",)

            if perm_ctx is None:
                return None

            if getattr(perm_ctx, "scene", None) == "group_digital_avatar":
                if inp.user_input is not None:
                    return ("reject", "[PERMISSION_DENIED] 数字分身场景不支持交互审批")
                level = await check_avatar_permission(
                    inp.normalized_tool_name,
                    inp.tool_args,
                    channel_id=str(getattr(perm_ctx, "channel_id", "") or ""),
                    session_id=None,
                    permission_key=inp.permission_key,
                    owner_scopes=permission_rail.projection_config_for(inp.ctx).get("owner_scopes", {}),
                )
                if level == "allow":
                    return ("approve",)
                return ("reject", "[PERMISSION_DENIED] 该工具未被授权在数字分身场景下使用")

            principal_user_id = str(getattr(perm_ctx, "principal_user_id", "") or "").strip()
            channel_id = str(getattr(perm_ctx, "channel_id", "") or "").strip()
            if not principal_user_id or not channel_id:
                return None

            # owner_scopes 是发布时保留的路由元数据；SDK 判定只收 key。
            perm_cfg = permission_rail.projection_config_for(inp.ctx)
            owner_scopes = perm_cfg.get("owner_scopes") if isinstance(perm_cfg, dict) else None
            if not isinstance(owner_scopes, dict) or not owner_scopes:
                return None

            scope_cfg = (owner_scopes.get(channel_id) or {}).get(principal_user_id)
            owner_level = _resolve_owner_scope_level(
                scope_cfg, inp.normalized_tool_name, inp.tool_args
            )
            if owner_level is None:
                return None
            if owner_level == "allow":
                # owner allow 不能绕过 NetGuard 或其他组件的 DENY。
                return None
            return ("reject", f"[PERMISSION_DENIED] 该工具未被授权 (owner_scopes: {owner_level})")

        def _get_permissions_snapshot():
            if is_enterprise():
                from agent_shield.tool_permission import get_permission_manager
                from jiuwenswarm.agents.harness.common.rails.permissions.config_loader import get_permissions_session_id

                rail = rail_box.get("rail")
                if rail is None:
                    raise RuntimeError("Permission persistence owner is unavailable")
                base = dict(get_permission_manager().get_config(rail.permission_key))
                return merge_session_permissions_overlay(base, session_id=get_permissions_session_id())
            # 企业版 Agent 模板 rail：工具校验跑在 DeepAgent supervisor Task
            # （start_interaction 时 create_task），不会继承请求 Task 上的
            # PERMISSIONS_AGENT_BASE；若这里再走 get_effective_permissions_config()
            # 会回落 yaml（常为 enabled:false）并覆盖模板配置。
            # 返回 None → rail 保持已发布的 _static_config（请求开头
            # _update_permission_rail 与 persist 的 update_config 会刷新它）。
            if config_source == "agent_template":
                return None
            # 检视意见 1：快照在 persist 合并（_persist_allow_always 以快照为
            # base 整体 update_config）等刷新点被重新消费，effective 源缺键 /
            # 误配时不归一，构建期播种的底线会被无键快照冲掉（引擎置空 → 全放
            # 行）。与构建期同源兜底，保证两处看到的白名单一致。
            snapshot = get_effective_permissions_config()
            _normalize_disabled_always_on_floor(snapshot)
            return snapshot

        host = ToolPermissionHost(
            get_permissions_snapshot=_get_permissions_snapshot,
            persist_allow_rule=_persist_allow_rule,
            resolve_workspace_dir=resolve_workspace_dir or get_workspace_dir,
            permission_yaml_path=get_config_file(),
            request_permission_confirmation=_request_permission_confirmation,
            permission_scene_hook=_permission_scene_hook,
        )

        # Skill 动态授权协调：默认权限 Rail 叠加 gate-handled 短路
        # （skill_tool/skill_complete 由 SkillAuthorizationRail 专属裁决，避免重复弹卡）。
        rail_cls = PermissionInterruptRail
        try:
            from jiuwenswarm.agents.harness.common.rails.permissions.skill_authorization_permission_rail import (
                SkillAuthorizationPermissionRail,
            )

            rail_cls = SkillAuthorizationPermissionRail
        except Exception:
            logger.debug(
                "[InterruptHelpers] SkillAuthorizationPermissionRail switch failed, "
                "fallback to PermissionInterruptRail",
                exc_info=True,
            )

        # skill_turbo 启用时使用子类，定制 skill_acceleration_exec 审批消息
        # （SkillTurboPermissionRail 继承 SkillAuthorizationPermissionRail，两种定制叠加）
        try:
            from jiuwenswarm.common.config import get_config as _get_cfg
            _cfg = _get_cfg()
            _react = _cfg.get("react", {}) if isinstance(_cfg, dict) else {}
            _st = _react.get("skill_turbo", {}) if isinstance(_react, dict) else {}
            if _st.get("enabled", False):
                from jiuwenswarm.server.runtime.skill_turbo.rails.permission_rail import (
                    SkillTurboPermissionRail,
                )
                rail_cls = SkillTurboPermissionRail
                logger.info("[InterruptHelpers] Using SkillTurboPermissionRail")
        except Exception:
            logger.debug(
                "[InterruptHelpers] SkillTurboPermissionRail switch failed, "
                "fallback to PermissionInterruptRail",
                exc_info=True,
            )

        from jiuwenswarm.agents.harness.common.rails.permissions.permission_key import (
            resolve_permission_key,
        )

        permission_key = resolve_permission_key(
            group_id=opts.group_id,
            bot_id=opts.bot_id,
            user_id=opts.user_id,
        )
        rail_factory = opts.rail_factory or rail_cls
        permission_rail = rail_factory(
            config=permission_config,
            tool_names=tool_names,
            llm=llm,
            model_name=model_name,
            host=host,
            permission_key=permission_key,
        )
        rail_box["rail"] = permission_rail
        logger.info(
            "[InterruptHelpers] PermissionInterruptRail created successfully "
            "with tool_names=%s key=%s",
            tool_names,
            permission_key,
        )
    except Exception as exc:
        logger.warning("[InterruptHelpers] PermissionInterruptRail create failed: %s", exc)
        permission_rail = None
    return permission_rail



def _read_value_field(value_obj: Any, field_name: str, default: Any = "") -> Any:
    if hasattr(value_obj, field_name):
        return getattr(value_obj, field_name, default)
    if isinstance(value_obj, dict):
        return value_obj.get(field_name, default)
    return default


def _normalize_tool_args(raw: Any) -> dict | None:
    if raw is None:
        return None
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str):
        try:
            parsed = json.loads(raw)
        except (ValueError, TypeError):
            return None
        return parsed if isinstance(parsed, dict) else None
    return None


def _is_ask_user_interrupt_value(value_obj: Any) -> bool:
    tool_name = str(_read_value_field(value_obj, "tool_name", "") or "").strip()
    if tool_name == "ask_user":
        return True
    if hasattr(value_obj, "payload_schema") and hasattr(value_obj, "questions"):
        return True
    if isinstance(value_obj, dict) and "payload_schema" in value_obj and "questions" in value_obj:
        return True
    return False


def _build_plain_ask_user_question(value_obj: Any) -> dict | None:
    """Build a free-text ask_user question when no structured options are present."""
    if not _is_ask_user_interrupt_value(value_obj):
        return None
    if _extract_questions_from_value(value_obj) is not None:
        return None

    query = ""
    tool_args = _normalize_tool_args(_read_value_field(value_obj, "tool_args", None))
    if isinstance(tool_args, dict):
        query = str(tool_args.get("query") or "").strip()
    if not query:
        query = str(_read_value_field(value_obj, "message", "") or "").strip()
    if not query:
        query = str(_read_value_field(value_obj, "question", "") or "").strip()
    if not query:
        return None

    return {
        "question": query,
        "header": "Question",
        "options": [],
        "multi_select": False,
    }


_PERMISSION_INTERRUPT_MARKERS = (
    "需要授权才能执行",
    "requires permission",
    "Permission denied",
    "安全风险评估",
)
# exit_plan_mode uses PlanApprovalInterruptRail (extends ConfirmInterruptRail)
_CONFIRM_INTERRUPT_TOOLS = frozenset({"switch_mode", "exit_plan_mode"})  


def _read_interrupt_fields(value_obj: Any) -> tuple[str, str, dict | None]:
    """Return ``(tool_name, message, tool_args)`` from an interrupt value object."""
    tool_name = ""
    message = ""
    tool_args: dict | None = None

    if hasattr(value_obj, "tool_name"):
        tool_name = str(getattr(value_obj, "tool_name", "") or "").strip()
    if hasattr(value_obj, "message"):
        message = str(getattr(value_obj, "message", "") or "").strip()
    if not message and hasattr(value_obj, "question"):
        message = str(getattr(value_obj, "question", "") or "").strip()
    tool_args = _normalize_tool_args(getattr(value_obj, "tool_args", None))

    if isinstance(value_obj, dict):
        tool_name = tool_name or str(value_obj.get("tool_name", "") or "").strip()
        message = message or str(
            value_obj.get("message", "") or value_obj.get("question", "") or ""
        ).strip()
        if tool_args is None:
            tool_args = _normalize_tool_args(value_obj.get("tool_args"))

    return tool_name, message, tool_args


def _is_permission_interrupt_message(message: str, tool_name: str) -> bool:
    """Heuristic: PermissionInterruptRail copy vs ConfirmInterruptRail copy."""
    normalized = message.strip()
    if any(marker in normalized for marker in _PERMISSION_INTERRUPT_MARKERS):
        return True
    if normalized.startswith("**工具 `") or normalized.startswith("**Tool `"):
        return True
    if tool_name and tool_name not in _CONFIRM_INTERRUPT_TOOLS:
        return True
    if normalized in {"", "Please approve or reject?"}:
        return tool_name not in _CONFIRM_INTERRUPT_TOOLS
    return False


def _parse_plan_metadata_from_message(message: str) -> tuple[str, str]:
    plan_path = ""
    plan_slug = ""
    path_match = re.search(r"\*\*Plan file:\*\* `([^`]+)`", message)
    if path_match:
        plan_path = path_match.group(1).strip()
    slug_match = re.search(r"\*\*Plan id:\*\* `([^`]+)`", message)
    if slug_match:
        plan_slug = slug_match.group(1).strip()
    return plan_path, plan_slug


def _resolve_interrupt_source(tool_name: str, message: str) -> str:
    if _is_permission_interrupt_message(message, tool_name):
        return "permission_interrupt"
    return "confirm_interrupt"


def convert_interactions_to_ask_user_question(state_outputs: list) -> dict | None:
    """Convert __interaction__ list to frontend chat.ask_user_question format.

    AskUserRail 中断: value 有 questions 字段，或 ask_user 的 plain query
        → source="ask_user_interrupt"
    PermissionRail 中断: value 无 questions 字段 → source="permission_interrupt"
    ConfirmInterruptRail 中断: 控制类工具确认 → source="confirm_interrupt"

    state_outputs 中的元素可能是:
    - InteractionOutput 对象 (有 id, value 属性, value 是 ToolCallInterruptRequest)
    - dict (有 id, value 键)
    """
    if not state_outputs:
        return None

    interactions = list(_iter_interactions(state_outputs))
    if not interactions:
        return None

    # A controller output can contain both a permission interrupt shell and the
    # real ask_user interrupt. Prefer the structured ask_user payload; otherwise
    # the frontend may receive an empty permission prompt and have no request_id
    # to resume the waiting tool call.
    for interaction in interactions:
        request_id, value_obj = _extract_interaction_parts(interaction)
        if not request_id:
            continue

        questions_raw = _extract_questions_from_value(value_obj)
        if questions_raw is None:
            continue

        questions = _build_multi_questions(questions_raw)
        return {
            "event_type": "chat.ask_user_question",
            "request_id": request_id,
            "questions": questions,
            "source": "ask_user_interrupt",
        }

    for interaction in interactions:
        request_id, value_obj = _extract_interaction_parts(interaction)
        if not request_id:
            continue

        plain_question = _build_plain_ask_user_question(value_obj)
        if plain_question:
            return {
                "event_type": "chat.ask_user_question",
                "request_id": request_id,
                "questions": [plain_question],
                "source": "ask_user_interrupt",
            }

    for interaction in interactions:
        request_id, value_obj = _extract_interaction_parts(interaction)
        if not request_id:
            continue

        question_data = extract_question_from_interaction(interaction)
        if not question_data:
            continue

        tool_name, message, _tool_args = _read_interrupt_fields(value_obj)
        source = _resolve_interrupt_source(tool_name, message)

        payload = {
            "event_type": "chat.ask_user_question",
            "request_id": request_id,
            "questions": [question_data],
            "source": source,
        }
        # Skill 动态授权审批卡：随事件顶层透传给前端结构化渲染（契约键冻结）。
        payload_schema = _read_value_field(value_obj, "payload_schema", None)
        if isinstance(payload_schema, dict):
            from openjiuwen.harness.security.skill_authorization import (
                SKILL_APPROVAL_CARD_EXTENSION_KEY,
            )

            card = payload_schema.get(SKILL_APPROVAL_CARD_EXTENSION_KEY)
            if isinstance(card, dict):
                payload[SKILL_APPROVAL_CARD_EXTENSION_KEY] = card
        if (
            source == "confirm_interrupt"
            and tool_name == "exit_plan_mode"
            and is_plan_approval_message(message)
        ):
            plan_content, plan_language = extract_plan_approval_content(message)
            resolved_plan_language = "en" if plan_language == "en" else "cn"
            payload["plan_content"] = plan_content
            payload["plan_language"] = resolved_plan_language
            payload["plan_approval_kind"] = "plan_approval"
            # Web 用的动作说明。TUI 忽略该字段，继续使用 questions[].options 的
            # approve / reject，因此两端行为互不影响。
            payload["plan_actions"] = build_plan_approval_actions(resolved_plan_language)
        plan_path = str(question_data.get("plan_path") or "").strip()
        plan_slug = str(question_data.get("plan_slug") or "").strip()
        if plan_path:
            payload["plan_path"] = plan_path
        if plan_slug:
            payload["plan_slug"] = plan_slug
        structured_approval = _classify_structured_approval(value_obj, question_data)
        if structured_approval:
            payload.update(structured_approval)
        return payload

    return None


def _iter_interactions(state_outputs: list) -> Any:
    """Yield interaction objects, flattening nested interaction lists."""
    for interaction in state_outputs:
        if isinstance(interaction, (list, tuple)):
            yield from _iter_interactions(list(interaction))
        else:
            yield interaction


def _extract_interaction_parts(interaction: Any) -> tuple[str, Any]:
    """Return ``(request_id, value)`` for dict or InteractionOutput-like objects."""
    if hasattr(interaction, "id"):
        request_id = getattr(interaction, "id", "")
        value_obj = interaction.value
    elif isinstance(interaction, dict):
        request_id = interaction.get("id", "")
        value_obj = interaction.get("value", {})
    else:
        return "", None

    return str(request_id or "").strip(), value_obj


def _extract_questions_from_value(value_obj: Any) -> list | None:
    """从 value 对象中提取 questions 列表.

    AskUserRail 的 value (ToolCallInterruptRequest) 有 questions 属性.
    如果 questions 存在且非空, 返回列表; 否则返回 None 表示不是 AskUserRail 中断.

    Additional source: StructuredAskUserRail puts `questions` in the tool call
    arguments, which are preserved in ToolCallInterruptRequest.tool_args.
    """
    # 1. Direct questions attribute on value_obj
    if hasattr(value_obj, 'questions'):
        qs = value_obj.questions
        if qs and len(qs) > 0:
            return qs
    elif isinstance(value_obj, dict):
        qs = value_obj.get("questions", [])
        if qs and len(qs) > 0:
            return qs

    # 2. questions embedded in tool_args (StructuredAskUserRail path)
    # ToolCallInterruptRequest.tool_args preserves the original tool call
    # arguments, including the `questions` parameter. task_interaction 载荷
    # 到达时值已是 model_dump 的 dict,tool_args 是键而非属性。
    tool_args = getattr(value_obj, 'tool_args', None)
    if tool_args is None and isinstance(value_obj, dict):
        tool_args = value_obj.get('tool_args')
    if tool_args is not None:
        if isinstance(tool_args, str):
            try:
                tool_args = json.loads(tool_args)
            except (ValueError, TypeError):
                pass
        if isinstance(tool_args, dict):
            qs = tool_args.get("questions", [])
            if qs and len(qs) > 0:
                return qs

    return None


def _build_multi_questions(questions_data: list) -> list:
    """Build frontend PendingQuestionItem list from questions data.

    有选项的问题: 保留原始选项 + 追加 __other__ (自定义输入)
    无选项的问题: 不追加 __other__, 前端应直接进入自由输入模式
    """
    questions = []
    for q in questions_data:
        raw_options = q.get("options", [])
        # Non-array options (e.g. "a,b") must not be iterated as characters (#2331).
        if not isinstance(raw_options, list):
            raw_options = []
        if raw_options:
            options = [_normalize_question_option(opt) for opt in raw_options if isinstance(opt, dict)]
            options.append({"label": "Other", "description": "Custom input"})
        else:
            options = []
        question_payload = {
            "question": q["question"],
            "header": q.get("header") or "Question",
            "options": options,
            "multi_select": q.get("multi_select", False),
        }
        preview = _normalize_question_preview(q.get("preview"))
        if preview is not None:
            question_payload["preview"] = preview
        questions.append(question_payload)
    return questions


def _extract_ui_options(value_obj: Any) -> list[dict[str, Any]]:
    options = getattr(value_obj, "ui_options", None) if hasattr(value_obj, "ui_options") else None
    if options is None and isinstance(value_obj, dict):
        options = value_obj.get("ui_options")
    return [item for item in options or [] if isinstance(item, dict)]


def _extract_tool_name(value_obj: Any) -> str:
    if hasattr(value_obj, "tool_name"):
        return str(getattr(value_obj, "tool_name", "") or "")
    if isinstance(value_obj, dict):
        return str(value_obj.get("tool_name") or "")
    return ""


def _extract_interrupt_metadata(value_obj: Any) -> dict[str, Any]:
    metadata = getattr(value_obj, "metadata", None)
    if metadata is None and isinstance(value_obj, dict):
        metadata = value_obj.get("metadata")
    return dict(metadata) if isinstance(metadata, dict) else {}


def _normalize_question_option(option: dict[str, Any]) -> dict[str, Any]:
    normalized = {
        "label": str(option.get("label") or option.get("value") or "").strip(),
        "description": str(option.get("description") or "").strip(),
    }
    value = option.get("value")
    if isinstance(value, str) and value:
        normalized["value"] = value
    preview = option.get("preview")
    if isinstance(preview, str) and preview.strip():
        normalized["preview"] = preview
    return normalized


def _normalize_question_preview(preview: Any) -> dict[str, Any] | None:
    if not isinstance(preview, dict):
        return None
    text = preview.get("text")
    if not isinstance(text, str) or not text.strip():
        return None

    normalized: dict[str, Any] = {"text": text}
    for field in ("title", "outline_ref"):
        value = preview.get(field)
        if isinstance(value, str):
            normalized[field] = value
    if preview.get("format") == "markdown":
        normalized["format"] = "markdown"
    editable = preview.get("editable")
    if isinstance(editable, bool):
        normalized["editable"] = editable
    meta = preview.get("meta")
    if isinstance(meta, dict):
        normalized["meta"] = dict(meta)
    return normalized


_PERMANENT_REMEMBER_LABELS = frozenset({
    "永久记住",
    "总是允许",  # OfficeClaw PermissionBridge global scope 回传标签
    "Always Allow",
    "always_allow",
    "allow_always",
})

_PERMANENT_REMEMBER_HINT_RE = re.compile(
    r"[；;]?\s*选择「永久记住」[^。\n]*[。.]?",
)

_UNIFIED_OPTION_HINT = (
    "\n\n> 选择「本次允许」仅放行本次调用；"
    "选择「关闭安全审计」将关闭安全审计，后续工具调用不再询问。"
)


def _default_interrupt_options() -> list[dict[str, str]]:
    """权限审批默认选项。

    企业版不提供「永久记住」：该能力依赖写回本地 config.yaml / session overlay，
    与 Agent permissions 模板权威源不一致，且当前 supervisor Task 下 session_id
    常丢失导致落盘失败。长期策略请改 Manager permissions 模板。
    """
    options = [
        {"label": "本次允许", "description": "仅本次授权执行"},
        {"label": "本会话内允许", "description": "本次会话内自动放行同类操作"},
        {"label": "拒绝", "description": "拒绝执行此工具"},
    ]
    if not is_enterprise():
        options.insert(
            2,
            {"label": "永久记住", "description": "写回磁盘，所有会话均自动放行"},
        )
    return options


def _is_permanent_remember_option(option: dict[str, Any]) -> bool:
    label = str(option.get("label") or "").strip()
    value = str(option.get("value") or "").strip()
    return label in _PERMANENT_REMEMBER_LABELS or value in _PERMANENT_REMEMBER_LABELS


def _strip_permanent_remember_hint(message: str) -> str:
    cleaned = _PERMANENT_REMEMBER_HINT_RE.sub("", message or "")
    return cleaned.strip()


def _rewrite_option_label_hint(message: str) -> str:
    """把上游选项提示统一改写为前端实际按钮文案。"""
    return re.sub(
        r"\n\n>\s*选择「[^」]+」[^\n]*",
        _UNIFIED_OPTION_HINT,
        message or "",
    )


def _plan_approval_interrupt_options(
    source: str,
    tool_name: str,
    message: str,
) -> list[dict[str, str]] | None:
    if not (
        source == "confirm_interrupt"
        and tool_name == "exit_plan_mode"
        and is_plan_approval_message(message)
    ):
        return None
    return build_plan_approval_options_from_message(message)


def _question_options_from_ui_options(
    value_obj: Any,
    source: str,
    tool_name: str,
    message: str,
) -> list[dict[str, Any]]:
    options = []
    for option in _extract_ui_options(value_obj):
        normalized = _normalize_question_option(option)
        if normalized["label"]:
            options.append(normalized)
    if options:
        # 仅过滤权限审批弹窗；技能演进等仍可保留「总是允许」。
        if is_enterprise() and source == "permission_interrupt":
            options = [
                option for option in options
                if not _is_permanent_remember_option(option)
            ]
        return options
    return _plan_approval_interrupt_options(source, tool_name, message) or _default_interrupt_options()


def _classify_structured_approval(
    value_obj: Any,
    question_data: dict[str, Any],
) -> dict[str, Any] | None:
    del question_data
    metadata = _extract_interrupt_metadata(value_obj)
    source = str(metadata.get("source") or "").strip()
    interrupt_kind = str(metadata.get("interrupt_kind") or "").strip()
    tool_name = _extract_tool_name(value_obj)

    is_evolution_interrupt = (
        source in EVOLUTION_INTERRUPT_METADATA_SOURCES
        or interrupt_kind == LEGACY_SKILL_EVOLUTION_APPROVAL_SOURCE
    )
    if not is_evolution_interrupt and tool_name not in SKILL_EVOLUTION_APPROVAL_TOOL_KINDS:
        return None
    approval_kind = str(metadata.get("approval_kind") or "").strip()
    if approval_kind not in {"evolve", "simplify"}:
        approval_kind = SKILL_EVOLUTION_APPROVAL_TOOL_KINDS.get(tool_name, "evolve")

    payload: dict[str, Any] = {
        "source": EVOLUTION_INTERRUPT_SOURCE,
        "approval_kind": approval_kind,
    }
    evolution_context = str(metadata.get("evolution_context") or "").strip()
    if evolution_context in {"agent", "team"}:
        payload["evolution_context"] = evolution_context
    return payload


def extract_question_from_interaction(payload: Any) -> dict | None:
    """Extract question info from a single interaction payload.

    Args:
        payload: InteractionOutput instance or dict

    Returns:
        Question format dict for frontend
    """
    if payload is None:
        return None

    if hasattr(payload, "value"):
        value_obj = payload.value
    elif isinstance(payload, dict):
        value_obj = payload.get("value", payload)
    else:
        return None

    tool_name, message, tool_args = _read_interrupt_fields(value_obj)
    source = _resolve_interrupt_source(tool_name, message)

    generic_confirm_message = message.strip() in {"", "Please approve or reject?"}
    needs_message = not message or (source == "confirm_interrupt" and generic_confirm_message)
    if tool_name and needs_message:
        if source == "confirm_interrupt":
            from jiuwenswarm.agents.harness.code.rails.code_confirm_interrupt_rail import (
                build_confirm_interrupt_message,
            )

            message = build_confirm_interrupt_message(tool_name, tool_args or {})
        elif not message:
            message = f"工具 `{tool_name}` 需要授权才能执行"

    plan_approval_options = _plan_approval_interrupt_options(source, tool_name, message)
    if plan_approval_options:
        header = "Exit Plan and Execute"
        question = strip_inline_plan_approval_choices(message)
    elif source == "confirm_interrupt":
        header = f"操作确认: {tool_name}" if tool_name else "操作确认"
        question = message
    else:
        header = f"权限审批: {tool_name}" if tool_name else "权限审批"
        question = message
        if source == "permission_interrupt":
            question = apply_permission_intent(question, tool_name, tool_args)
            from jiuwenswarm.agents.harness.common.rails.permissions.tool_permission_context import (
                TOOL_PERMISSION_CHANNEL_ID,
            )

            channel = (TOOL_PERMISSION_CHANNEL_ID.get() or "").strip().lower()
            if channel in _CUSTOM_OPTION_HINT_CHANNELS:
                question = _rewrite_option_label_hint(question)
            elif is_enterprise():
                question = _strip_permanent_remember_hint(question)
            try:
                from jiuwenswarm.gateway.channel_manager.web.sensitive_mask import (
                    mask_permission_question,
                )

                question = mask_permission_question(question)
            except Exception as exc:
                logger.warning(
                    "[InterruptHelpers] mask_permission_question failed: %s", exc
                )

    return {
        "question": question,
        "header": header,
        "options": _question_options_from_ui_options(value_obj, source, tool_name, message),
        "multi_select": False,
    }
