# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""子 Agent Skill 执行期的权限裁决 rail：ASK 走 Future 委托，不抛 checkpoint。

dev-stable 适配说明（相对 0708
``jiuwenclaw...deep_agent/rails/subagent_permission_rail.py``）：

- 基类为 agent-core ``openjiuwen.harness.rails.interrupt.confirm_rail.ConfirmInterruptRail``；
- Check：父已登记的 ``permission_key``，或 ``assemble_temp_permission_config``
  一次性 ``config=``（会话 / Skill overlay）；不 new 嵌套 PermissionInterruptRail；
- agent-core ``PermissionResult`` 无 ``risk`` 字段：审批卡不再展示风险等级；
- ``EXCLUDED_TOOLS_SPAWN``（见 ``leader_exclusive_tools``）由装配期
  ``excluded_spawn_tools`` 在 GP inject 的 ``tools=`` 参数剔除；本 rail
  保留同名集合作执行期深防御，命中即无条件拒绝。
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
from collections.abc import Callable
from pathlib import Path
from typing import Any

from openjiuwen.core.single_agent.rail.base import AgentCallbackContext
from openjiuwen.harness.rails.interrupt.confirm_rail import ConfirmInterruptRail
from openjiuwen.harness.rails.security.tool_security_rail import TOOL_NAME_ALIASES
from openjiuwen.harness.rails.skills.skill_authorization_rail import (
    _resolve_session_id,
)
from openjiuwen.harness.rails.skills.skill_lifecycle_events import (
    extract_skill_lifecycle_event,
    is_root_skill_load,
    is_skill_authorization_gate_call,
    is_skill_complete,
    parse_tool_call_arguments,
)
from openjiuwen.harness.security.models import PermissionLevel, PermissionResult
from openjiuwen.harness.security.permission_checks import fail_closed_permission_callback
from openjiuwen.harness.security.skill_authorization import (
    is_skill_authorization_enabled,
)
from openjiuwen.harness.security.skill_authorization.grant_store import (
    SkillGrantStore,
    get_skill_grant_store,
)
from openjiuwen.harness.security.skill_authorization.subagent_approval_registry import (
    ApprovalExpirySender,
    ApprovalSender,
    SubagentApprovalCancelled,
    SubagentApprovalCapacityError,
    SubagentApprovalKind,
    SubagentApprovalRegistry,
    SubagentApprovalRequest,
    SubagentApprovalTimeout,
    get_subagent_approval_registry,
)

from jiuwenswarm.agents.harness.common.rails.leader_exclusive_tools import (
    EXCLUDED_TOOLS_SPAWN,
)
from jiuwenswarm.agents.harness.common.rails.permissions.config_loader import (
    get_effective_permissions_config,
)
from jiuwenswarm.agents.harness.common.rails.permissions.permission_runtime import (
    is_routine_session_ask,
    reject_unattended_ask,
)
from jiuwenswarm.agents.harness.common.rails.permissions.owner_scopes import (
    TOOL_PERMISSION_CONTEXT,
    _resolve_owner_scope_level,
)
from jiuwenswarm.agents.harness.common.rails.subagent_skill_authorization_rail import (
    _resolve_subagent_scope,
    build_context_expiry_sender,
    emit_subagent_approval,
    _parent_stream_session,
)

logger = logging.getLogger(__name__)

# EXCLUDED_TOOLS_SPAWN：装配期由 GP inject 的 tools 过滤剔除；此处作执行期深防御。

_SEVERITY = {PermissionLevel.ALLOW: 0, PermissionLevel.ASK: 1, PermissionLevel.DENY: 2}

#: 同一调用被拒绝/审批超时后的统一提示；before 拒绝与 after 强制收口共用。
_REJECTED_RETRY_TOOL_RESULT = (
    "[PERMISSION_DENIED] 相同的子 Agent 工具调用已被拒绝或审批超时"
)

_APPROVAL_PREVIEW_MAX_CHARS = 2000


class _GrantStorePublishedView:
    """Adapt SkillGrantStore to assemble_temp_permission_config's scopes protocol."""

    def __init__(self, store: SkillGrantStore) -> None:
        self._store = store

    def get_active(self, session_id: str, scope: str) -> Any:
        read = getattr(self._store, "get_active_for_permission", None)
        if read is None:
            read = self._store.get_active
        return read(session_id, scope)

    def has_active_grant(self, session_id: str, scope: str) -> bool:
        return self.get_active(session_id, scope) is not None


def _format_tool_args_preview(tool_name: str, tool_args: Any) -> str:
    """Render the concrete approval target without allowing an unbounded card."""
    args = tool_args if isinstance(tool_args, dict) else {}
    preview = ""
    if tool_name in {"bash", "mcp_exec_command", "create_terminal"}:
        for key in ("command", "cmd", "script", "input"):
            value = args.get(key)
            if isinstance(value, str) and value.strip():
                preview = value.strip()
                break
    if not preview:
        try:
            preview = json.dumps(args, ensure_ascii=False, sort_keys=True, default=str)
        except (TypeError, ValueError):
            preview = str(args)
    if len(preview) > _APPROVAL_PREVIEW_MAX_CHARS:
        preview = preview[:_APPROVAL_PREVIEW_MAX_CHARS] + "…"
    return "\n".join(f"    {line}" for line in (preview or "{}").splitlines())


def build_tool_permission_approval_sender() -> ApprovalSender:
    """默认审批 sender：经父会话 ``write_stream`` 下发子 Agent 工具审批卡。

    dev-stable 的 ``PermissionResult`` 无 ``risk`` 字段，审批卡不展示风险等级。
    父 session 缺失时抛错，由 rail 按审批通道异常 fail-closed。
    """

    async def send(request: SubagentApprovalRequest) -> None:
        session = _parent_stream_session()
        if session is None:
            raise RuntimeError("subagent approval session unavailable")
        payload = request.payload if isinstance(request.payload, dict) else {}
        tool_name = str(payload.get("tool_name") or "").strip()
        tool_args = payload.get("tool_args")
        skill_name = str(payload.get("skill_name") or "").strip()
        reason = str(payload.get("reason") or "").strip()
        from jiuwenswarm.agents.harness.common.rails.interrupt.interrupt_helpers import (
            build_permission_intent_headline,
        )

        headline = build_permission_intent_headline(tool_name, tool_args)
        question_parts = []
        if headline:
            question_parts += [headline, "\n\n"]
        question_parts += [
            f"**工具 `{tool_name}` 需要授权才能执行**\n\n",
            f"> 发起方：子 Agent `{request.agent_scope_id}`"
            f"（当前 Skill：`{skill_name}`）",
            "\n\n**关键参数或命令：**\n\n",
            _format_tool_args_preview(tool_name, tool_args),
        ]
        if reason:
            question_parts.append(f"\n\n**权限原因：** {reason}")
        await emit_subagent_approval(
            session,
            request,
            header=f"权限审批: {tool_name}",
            question="".join(question_parts),
            options=[
                {"label": "本次允许", "description": "仅本次授权执行"},
                {"label": "拒绝", "description": "拒绝本次工具调用"},
            ],
        )

    return send


def _tighten_permission_level(
    base_level: PermissionLevel,
    owner_level: str | None,
) -> PermissionLevel:
    """Apply owner scope as a restriction after the Skill-aware engine result."""
    normalized = owner_level.strip().lower() if isinstance(owner_level, str) else ""
    try:
        owner = PermissionLevel(normalized)
    except ValueError:
        return base_level
    return owner if _SEVERITY.get(owner, 0) > _SEVERITY.get(base_level, 0) else base_level


class SubagentPermissionRail(ConfirmInterruptRail):
    """Apply normal tool permission semantics during a subagent Skill window.

    Check uses the inherited parent Manager key (or one-shot temp config with
    session/Skill overlays). ASK is delegated to the parent session via Future —
    never by constructing a nested PermissionInterruptRail.
    """

    priority: int = 90

    def __init__(
        self,
        *,
        agent_scope_id: str,
        permission_key: str | None = None,
        grant_store: SkillGrantStore | None = None,
        approval_registry: SubagentApprovalRegistry | None = None,
        approval_sender: ApprovalSender | None = None,
        approval_expiry_sender: ApprovalExpirySender | None = None,
        approval_timeout: float = 120.0,
        config_provider: Callable[[], dict[str, Any]] | None = None,
        session_id: str | None = None,
        workspace_root: Any = None,
    ) -> None:
        super().__init__(tool_names=[])
        self._agent_scope_id = (agent_scope_id or "").strip()
        from openjiuwen.harness.security.permission_key import DEFAULT_KEY

        self._permission_key = (
            permission_key.strip()
            if isinstance(permission_key, str) and permission_key.strip()
            else DEFAULT_KEY
        )
        self._grant_store = grant_store or get_skill_grant_store()
        self._approval_registry = approval_registry or get_subagent_approval_registry()
        self._approval_sender = (
            approval_sender
            if approval_sender is not None
            else build_tool_permission_approval_sender()
        )
        self._approval_expiry_sender = (
            approval_expiry_sender
            if approval_expiry_sender is not None
            else build_context_expiry_sender()
        )
        self._approval_timeout = approval_timeout
        self._config_provider = config_provider or get_effective_permissions_config
        self._approval_session_id = (session_id or "").strip()
        self._sessions_root: Path | None = None
        self._workspace_root = Path(workspace_root) if workspace_root else None
        self._rejected_call_fingerprints: set[str] = set()

    def set_sessions_root(self, sessions_root: Path) -> None:
        """Keep only trusted parent identity across child callback tasks."""
        self._sessions_root = sessions_root

    def _resolve_scope(self, ctx: AgentCallbackContext) -> tuple[str, str] | None:
        return _resolve_subagent_scope(
            ctx,
            agent_scope_id=self._agent_scope_id,
            approval_session_id=self._approval_session_id,
            session_resolver=_resolve_session_id,
        )

    def _enabled(self) -> bool:
        try:
            return is_skill_authorization_enabled(self._config_provider())
        except Exception:  # noqa: BLE001
            logger.warning(
                "[skill_authorization] subagent.permission.flag_read_failed",
                exc_info=True,
            )
            raise

    def _base_permission_config(self) -> dict[str, Any]:
        config = self._config_provider() if callable(self._config_provider) else {}
        return dict(config) if isinstance(config, dict) else {}

    async def _adjudicate_tool_call(
        self,
        tool_name: str,
        tool_args: dict[str, Any],
        *,
        session_id: str,
        agent_scope_id: str,
    ) -> tuple[Any, dict[str, Any]]:
        """Same check rules as the parent rail; no nested PermissionInterruptRail."""
        from jiuwenswarm.agents.harness.common.rails.permissions.permission_runtime import (
            check_permission_by_key,
            check_permission_by_temp_config,
        )
        from jiuwenswarm.agents.harness.common.rails.permissions.temp_permission_config import (
            assemble_temp_permission_config,
        )

        base = self._base_permission_config()
        temp = assemble_temp_permission_config(
            base,
            session_id=session_id,
            agent_scope_id=agent_scope_id,
            published_scopes=_GrantStorePublishedView(self._grant_store),
        )
        if temp is not None:
            return await check_permission_by_temp_config(tool_name, tool_args, temp), temp

        keyed = await check_permission_by_key(
            tool_name, tool_args, self._permission_key or "default",
        )
        if keyed is None:
            return (
                PermissionResult(
                    PermissionLevel.DENY,
                    "permission_key:unregistered",
                    "Permission key is not registered",
                ),
                base,
            )
        return keyed, base

    @staticmethod
    def _approved(answer: Any) -> bool:
        if isinstance(answer, list):
            return any(SubagentPermissionRail._approved(item) for item in answer)
        if not isinstance(answer, dict):
            return False
        selected = answer.get("selected_options")
        return isinstance(selected, list) and any(
            str(item).strip() in {"本次允许", "允许"}
            for item in selected
        )

    @staticmethod
    def _explicitly_rejected(answer: Any) -> bool:
        if isinstance(answer, list):
            return any(SubagentPermissionRail._explicitly_rejected(item) for item in answer)
        if not isinstance(answer, dict):
            return False
        selected = answer.get("selected_options")
        return isinstance(selected, list) and any(
            str(item).strip() == "拒绝" for item in selected
        )

    @staticmethod
    def _call_fingerprint(
        *,
        skill_name: str,
        tool_name: str,
        tool_args: dict[str, Any],
    ) -> str:
        """Hash a stable call identity without retaining sensitive raw arguments."""
        canonical = json.dumps(
            {
                "skill_name": skill_name,
                "tool_name": TOOL_NAME_ALIASES.get(tool_name, tool_name),
                "tool_args": tool_args,
            },
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            default=str,
        )
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    @fail_closed_permission_callback
    async def before_tool_call(self, ctx: AgentCallbackContext) -> None:
        # 执行期兜底：EXCLUDED_TOOLS_SPAWN 中的工具在装配时已从子 Agent 工具列表
        # 剔除；若经其他路径混入子 Agent（如继承异常、直接注入），在此无条件拒绝。
        # 与工具列表剔除保持一致，且不受动态授权开关影响。
        excluded_tool_name = str(getattr(ctx.inputs, "tool_name", "") or "")
        if excluded_tool_name in EXCLUDED_TOOLS_SPAWN:
            tool_call = ctx.inputs.tool_call
            logger.warning(
                "[skill_authorization] subagent.permission.excluded_tool tool=%s scope=%s",
                excluded_tool_name,
                self._agent_scope_id,
            )
            decision = self.reject(
                tool_result=(
                    f"[PERMISSION_DENIED] {excluded_tool_name} 为主 Agent 专属工具，"
                    "子 Agent 不允许执行"
                ),
            )
            ctx.extra["_interrupt_decision"] = decision
            self._apply_decision(ctx, tool_call, excluded_tool_name, decision)
            return
        if not self._enabled():
            return
        permission_config = self._config_provider()
        if not permission_config.get("enabled", False):
            # Permissions are off, so no scoped config is ever published here.
            # Looking one up would deny every subagent tool call.
            return
        permission_context = TOOL_PERMISSION_CONTEXT.get()
        if (
            permission_context is not None
            and permission_context.scene == "group_digital_avatar"
        ):
            # 数字分身使用既有专用裁决，动态授权不得接管。
            return
        scope = self._resolve_scope(ctx)
        if scope is None:
            return
        session_id, agent_scope_id = scope
        if self._sessions_root is not None:
            from jiuwenswarm.agents.harness.common.rails.permissions.skill_authorization.file_store import (
                bind_session_file_context,
            )

            bind_session_file_context(session_id, self._sessions_root)
        read_execution = getattr(
            self._grant_store,
            "get_active_skill_execution_for_permission",
            self._grant_store.get_active_skill_execution,
        )
        active_skill_name = read_execution(
            session_id,
            agent_scope_id,
        )
        if active_skill_name is None:
            return

        tool_call = ctx.inputs.tool_call
        tool_name = ctx.inputs.tool_name
        tool_args = parse_tool_call_arguments(tool_call)
        if is_skill_authorization_gate_call(
            tool_name,
            tool_args,
            permission_config,
        ):
            return

        key = self._permission_key or "default"
        normalized = TOOL_NAME_ALIASES.get(tool_name, tool_name)
        result, config = await self._adjudicate_tool_call(
            normalized, tool_args, session_id=session_id, agent_scope_id=agent_scope_id,
        )

        # 与主 Agent 一致：owner_scopes 只能在引擎（含 Skill overlay）之后收紧。
        try:
            perm_ctx = TOOL_PERMISSION_CONTEXT.get()
            if perm_ctx is not None and perm_ctx.principal_user_id:
                owner_scopes = config.get("owner_scopes", {}) if isinstance(config, dict) else {}
                cid = perm_ctx.channel_id.strip()
                uid = perm_ctx.principal_user_id.strip()
                channel_scopes = owner_scopes.get(cid) or {} if isinstance(owner_scopes, dict) else {}
                scope_cfg = channel_scopes.get(uid) if isinstance(channel_scopes, dict) else None
                owner_level = _resolve_owner_scope_level(
                    scope_cfg,
                    TOOL_NAME_ALIASES.get(tool_name, tool_name),
                    tool_args,
                )
                tightened = _tighten_permission_level(result.permission, owner_level)
                if tightened != result.permission:
                    result.permission = tightened
                    result.matched_rule = (
                        f"{result.matched_rule or 'permission_engine'}|owner_scopes:{owner_level}"
                    )
                    result.reason = f"owner_scopes 将权限收紧为 {tightened.value}"
        except Exception:  # noqa: BLE001 — owner 上下文存在时异常必须拒绝
            logger.warning(
                "[skill_authorization] subagent.permission.owner_scope_failed",
                exc_info=True,
            )
            result.permission = PermissionLevel.DENY
            result.matched_rule = "owner_scopes:evaluation_error"
            result.reason = "owner_scopes 权限评估失败"
        if result.permission == PermissionLevel.ALLOW:
            decision = self.approve()
        elif result.permission == PermissionLevel.DENY:
            decision = self.reject(
                tool_result=f"[PERMISSION_DENIED] {result.reason or 'Operation not allowed'}",
            )
        else:
            call_fingerprint = self._call_fingerprint(
                skill_name=active_skill_name,
                tool_name=tool_name,
                tool_args=tool_args,
            )
            if call_fingerprint in self._rejected_call_fingerprints:
                decision = self.reject(tool_result=_REJECTED_RETRY_TOOL_RESULT)
                # 不能在 before hook 直接 request_force_finish：agent-core 会跳过
                # railed 方法体并返回 None，破坏工具结果二元组。after hook 再终止。
                ctx.extra["_subagent_force_finish"] = True
            else:
                decision = await self._resolve_ask(
                    session_id=session_id,
                    agent_scope_id=agent_scope_id,
                    tool_call=tool_call,
                    tool_name=tool_name,
                    tool_args=tool_args,
                    reason=result.reason,
                    result=result,
                    skill_name=active_skill_name,
                    call_fingerprint=call_fingerprint,
                )
        ctx.extra["_interrupt_decision"] = decision
        self._apply_decision(ctx, tool_call, tool_name, decision)
        from openjiuwen.core.common.security.outbound import OUTBOUND_PERMISSION_KEY

        ctx.extra = dict(ctx.extra)
        ctx.extra.pop(OUTBOUND_PERMISSION_KEY, None)
        if isinstance(config, dict) and config.get("net_guard", {}).get("enabled", False):
            ctx.extra[OUTBOUND_PERMISSION_KEY] = key

    async def _resolve_ask(
        self,
        *,
        session_id: str,
        agent_scope_id: str,
        tool_call: Any,
        tool_name: str,
        tool_args: dict[str, Any],
        reason: str | None,
        result: PermissionResult,
        skill_name: str,
        call_fingerprint: str,
    ):
        # 此 rail 不走通用宿主确认回调，必须使用 wiring 绑定的可信主会话
        # 身份补齐 cron 无人值守裁决；子会话 ID 或工具参数都不是身份依据。
        from jiuwenswarm.edition import is_enterprise

        unattended_session_id = self._approval_session_id or session_id
        unattended = is_enterprise() and unattended_session_id.startswith("cron_")
        if unattended and is_routine_session_ask(result, tool_name):
            return self.approve()
        if unattended:
            reject_unattended_ask(
                session_id=unattended_session_id,
                tool_name=tool_name,
                tool_args=tool_args,
                result=result,
                audit_logger=logger,
            )
            return self.reject(
                tool_result=(
                    f"[PERMISSION_DENIED] 定时任务无人值守，操作未获执行授权："
                    f"{result.reason or '需要权限确认'}"
                ),
            )

        from openjiuwen.harness.security.skill_authorization import (
            get_skill_authorization_generation,
        )

        authorization_generation = get_skill_authorization_generation()
        if self._approval_sender is None:
            return self.reject(
                tool_result="[PERMISSION_DENIED] 子 Agent 权限审批通道不可用",
            )
        tool_call_id = str(getattr(tool_call, "id", "") or "")
        try:
            answer = await self._approval_registry.request(
                kind=SubagentApprovalKind.TOOL_PERMISSION,
                session_id=self._approval_session_id or session_id,
                agent_scope_id=agent_scope_id,
                tool_call_id=tool_call_id,
                payload={
                    "tool_name": tool_name,
                    "tool_args": tool_args,
                    "skill_name": skill_name,
                    "reason": reason or "Operation requires approval",
                },
                sender=self._approval_sender,
                expiry_sender=self._approval_expiry_sender,
                timeout=self._approval_timeout,
            )
        except SubagentApprovalTimeout as exc:
            # queue/dispatch timeouts mean the card was never shown (or only
            # partially shown); do not poison the rejected-call fingerprint, so
            # a retry can ask again. Older agent-core pins have no phase and
            # behave as a displayed-card response timeout.
            if getattr(exc, "phase", "response") in {"queue", "dispatch"}:
                logger.warning(
                    "[skill_authorization] subagent.permission.ask_not_dispatched_timeout "
                    "session=%s scope=%s tool=%s",
                    session_id,
                    agent_scope_id,
                    tool_name,
                )
                return self.reject(
                    tool_result="[PERMISSION_DENIED] 子 Agent 权限审批排队或下发超时，请重试",
                )
            self._rejected_call_fingerprints.add(call_fingerprint)
            logger.warning(
                "[skill_authorization] subagent.permission.ask_timeout session=%s scope=%s tool=%s",
                session_id,
                agent_scope_id,
                tool_name,
            )
            return self.reject(
                tool_result="[PERMISSION_DENIED] 子 Agent 权限审批超时",
            )
        except asyncio.TimeoutError:
            logger.warning(
                "[skill_authorization] subagent.permission.ask_sender_timeout "
                "session=%s scope=%s tool=%s",
                session_id,
                agent_scope_id,
                tool_name,
            )
            return self.reject(
                tool_result="[PERMISSION_DENIED] 子 Agent 权限审批通道超时",
            )
        except (SubagentApprovalCancelled, SubagentApprovalCapacityError):
            return self.reject(
                tool_result="[PERMISSION_DENIED] 子 Agent 权限审批已取消或请求过多",
            )
        except Exception:  # noqa: BLE001 — 审批通道异常 fail-closed：仅拒绝当前调用
            logger.warning(
                "[skill_authorization] subagent.permission.ask_channel_error session=%s scope=%s tool=%s",
                session_id,
                agent_scope_id,
                tool_name,
                exc_info=True,
            )
            return self.reject(
                tool_result="[PERMISSION_DENIED] 子 Agent 权限审批通道异常",
            )
        if not self._enabled():
            return self.reject(
                tool_result="[PERMISSION_DENIED] Skill 动态授权功能已关闭",
            )
        if authorization_generation != get_skill_authorization_generation():
            return self.reject(
                tool_result="[PERMISSION_DENIED] Skill 动态授权配置已变更",
            )
        if self._grant_store.get_active_skill_execution(
            session_id,
            agent_scope_id,
        ) != skill_name:
            return self.reject(
                tool_result="[PERMISSION_DENIED] Skill 执行作用域已结束或发生变化",
            )
        if self._approved(answer):
            return self.approve()
        if self._explicitly_rejected(answer):
            self._rejected_call_fingerprints.add(call_fingerprint)
        return self.reject(tool_result="[PERMISSION_DENIED] 用户未批准子 Agent 工具调用")

    async def after_tool_call(self, ctx: AgentCallbackContext) -> None:
        event = extract_skill_lifecycle_event(ctx)
        if is_root_skill_load(event) or is_skill_complete(event):
            self._rejected_call_fingerprints.clear()
        if not ctx.extra.pop("_subagent_force_finish", False):
            return
        ctx.request_force_finish({
            "output": _REJECTED_RETRY_TOOL_RESULT,
            "result_type": "answer",
        })


__all__ = [
    "EXCLUDED_TOOLS_SPAWN",
    "SubagentPermissionRail",
    "build_tool_permission_approval_sender",
]
