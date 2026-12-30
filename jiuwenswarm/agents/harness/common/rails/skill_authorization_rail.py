# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Expose the skill gate's scope resolution to the permission rail."""

import logging

import portalocker
from openjiuwen.core.foundation.tool.base import ToolCard
from openjiuwen.core.foundation.tool.schema import ToolOutput
from openjiuwen.core.foundation.tool import ToolExposure
from openjiuwen.core.foundation.tool.function.function import LocalFunction
from openjiuwen.core.runner.callback.errors import AbortError
from openjiuwen.core.single_agent.rail.base import AgentCallbackContext, AgentCallbackEvent
from openjiuwen.harness.rails.skills.skill_authorization_rail import (
    SkillAuthorizationRail as CoreSkillAuthorizationRail,
)

from .permissions.skill_authorization.model_scope import (
    bind_skill_history, ends_skill_step_batch, mark_step_tools, step_alias, unscoped_call,
)
from .permissions.tool_permission_context import cron_approval_denial, is_unattended_cron_turn

logger = logging.getLogger(__name__)
_MODEL_SCOPE = "_swarm_skill_model_scope"
_EMPTY_RETRY = "_swarm_skill_empty_retry"


def _audit_skill_authorize(event: str, skill_name: str) -> None:
    """EVT only. Auto-approve, reuse, and a missing confirmation card do not call this."""
    try:
        from jiuwenswarm.telemetry.audit import audit_claw_log

        audit_claw_log(
            submdl="agent",
            proc="skill_authorize",
            success=False,
            desc=event,
            message=event,
            extra={"skill_name": skill_name},
        )
    except Exception:  # noqa: BLE001
        logger.warning("skill_authorize audit skipped", exc_info=True)


class SkillAuthorizationRail(CoreSkillAuthorizationRail):
    """Skill gate with a public scope resolver for host integration."""

    inherit_to_subagents = False
    _unscoped_step_hint = (
        "Tool was not executed. If this step is prescribed by the active skill, retry now with "
        "{tool} and the same arguments. Do not end the skill for this naming error. "
        "For independent work, call skill_complete first."
    )

    def init(self, agent) -> None:
        existing = agent.ability_manager.get("skill_complete")
        if existing is not None and existing is getattr(self, "_complete_card", None):
            return
        if not self._feature_enabled() or agent.ability_manager.get("skill_complete") is not None:
            return
        card = ToolCard(
            id="skill_complete", name="skill_complete",
            exposure=ToolExposure.DIRECT,
            description=(
                "Required immediately after the final skill step, including on failure or cancellation. "
                "Call separately before any independent user request, another skill or the final answer."
            ),
            input_params={"type": "object", "properties": {"skill_name": {"type": "string"}},
                          "required": ["skill_name"]},
            parallel_safe=False,
        )

        async def complete(skill_name: str) -> dict:
            return {"skill_name": skill_name, "completed": True}

        agent.ability_manager.add_ability(card, LocalFunction(card=card, func=complete))
        self._complete_card = card

    def uninit(self, agent) -> None:
        card = getattr(self, "_complete_card", None)
        if card is not None and agent.ability_manager.get("skill_complete") is card:
            agent.ability_manager.remove_ability("skill_complete")

    def _invoke_session_id(self, ctx):
        return getattr(self, "_session_id", None) or super()._invoke_session_id(ctx)

    def _resolve_scope(self, ctx):
        sid = getattr(self, "_session_id", None)
        return (sid, self._agent_scope_id) if sid else super()._resolve_scope(ctx)

    def resolve_scope(self, ctx: AgentCallbackContext) -> tuple[str, str] | None:
        """Reuse the gate's scope resolution without changing authorization rules."""
        return self._resolve_scope(ctx)

    @property
    def session_id(self) -> str | None:
        return getattr(self, "_session_id", None)

    @property
    def sessions_root(self):
        return getattr(self, "_sessions_root", None)

    def bind_session(self, session_id: str, sessions_root) -> None:
        self._session_id = session_id.strip() or None
        self.set_sessions_root(sessions_root)

    def feature_enabled(self) -> bool:
        return self._feature_enabled()

    def uses_permission_engine(self, engine) -> bool:
        """Whether the gate still shares the given rail's permission base.

        manager 架构下 gate 以 ``permission_key`` 寻址判定基座：传入 rail 时比较
        key；engine-only 过渡构造仍按实例身份比较。
        """
        if self._permission_key is not None:
            return getattr(engine, "permission_key", None) == self._permission_key
        return self._engine is engine

    def build_child_rails(self, scope: str, workspace, registry):
        from .subagent_permission_rail import SubagentPermissionRail, build_tool_permission_approval_sender
        from .subagent_skill_authorization_rail import (
            SubagentSkillAuthorizationRail, build_context_approval_sender, build_context_expiry_sender,
        )

        def approval_session():
            return getattr(self, "_approval_stream_session", None)

        expiry = build_context_expiry_sender(approval_session)
        child_gate = SubagentSkillAuthorizationRail(
            session_id=self.session_id, agent_scope_id=scope, permission_key=self._permission_key,
            grant_store=self.store, skill_resolver=self._skill_resolver, trust_resolver=self._trust_resolver,
            config_provider=self._config_provider, scene_bypass=self._scene_bypass,
            approval_sender=build_context_approval_sender(approval_session),
            approval_expiry_sender=expiry, approval_registry=registry,
        )
        permission = SubagentPermissionRail(
            session_id=self.session_id, agent_scope_id=scope, workspace_root=workspace,
            grant_store=self.store, config_provider=self._config_provider,
            approval_sender=build_tool_permission_approval_sender(approval_session),
            approval_expiry_sender=expiry, approval_registry=registry,
        )
        child_gate.set_sessions_root(self.sessions_root)
        permission.set_sessions_root(self.sessions_root)
        return child_gate, permission

    def set_sessions_root(self, sessions_root) -> None:
        """Carry trusted tenant identity across supervisor/checkpoint tasks."""
        self._sessions_root = sessions_root

    def _bind_session_files(self, ctx, *, sync_policy: bool = True) -> None:
        from jiuwenswarm.agents.harness.common.rails.permissions.skill_authorization.file_store import (
            bind_session_file_context,
        )

        scope = self.resolve_scope(ctx)
        root = getattr(self, "_sessions_root", None)
        if scope is not None and root is not None:
            bind_session_file_context(scope[0], root)
            sync = getattr(self.store, "sync_feature_state", None)
            enabled = self._feature_enabled()
            # Rebind identity after the tool, without a second unchanged-policy
            # transaction. A policy disabled during the call still retires it.
            if callable(sync) and (sync_policy or not enabled):
                try:
                    sync(scope[0], enabled=enabled)
                except (
                    OSError, ValueError, TypeError, RuntimeError,
                    portalocker.exceptions.LockException,
                ) as exc:
                    raise AbortError(
                        "Skill authorization storage unavailable; retry the request"
                    ) from exc

    async def _run_approval_flow(self, call) -> None:
        """Guard both local and delegated approvals before recording a pending request."""
        if is_unattended_cron_turn(getattr(call, "session_id", None)):
            reason = cron_approval_denial(call.manifest.skill_name)
            self._apply_decision(call.ctx, call.tool_call, call.tool_name, self.reject(tool_result=reason))
            # A string result with a nonempty message can look like a successful skill load.
            call.ctx.inputs.tool_result = ToolOutput(success=False, error=reason)
            call.ctx.extra["_cron_skill_denial"] = reason
            return
        await self._request_skill_approval(call)

    async def _request_skill_approval(self, call) -> None:
        """Log the confirmation card and the later selection. No card means no log."""
        try:
            user_input = self._get_user_input(call.ctx, call.tool_call_id)
            skill_name = str(getattr(getattr(call, "manifest", None), "skill_name", "") or "")
            if user_input is None:
                from openjiuwen.harness.security.skill_authorization.grant_store import (
                    get_skill_authorization_generation,
                )

                shown = (
                    call.authorization_generation == get_skill_authorization_generation()
                    and self._feature_enabled()
                )
                if shown:
                    _audit_skill_authorize("skill_authorize_check", skill_name)
            else:
                _audit_skill_authorize("skill_authorize_decision", skill_name)
        except Exception:  # noqa: BLE001
            logger.warning("skill_authorize audit skipped", exc_info=True)
        await super()._run_approval_flow(call)

    def callback_priority(self, event: AgentCallbackEvent) -> int:
        if event == AgentCallbackEvent.BEFORE_MODEL_CALL:
            # Both disclosure modes filter by registered name before we add skill_step__ aliases.
            from openjiuwen.harness.rails.progressive_tool_rail import ProgressiveToolRail

            from .tool_retrieval_prompt_rail import ToolRetrievalPromptRail

            return min(ProgressiveToolRail.priority, ToolRetrievalPromptRail.priority) - 1
        return super().callback_priority(event)

    def _finish_empty_retry(self, ctx: AgentCallbackContext) -> None:
        pending = ctx.extra.pop(_EMPTY_RETRY, None)
        if pending is None:
            return
        scope, active = pending
        try:
            self._bind_session_files(ctx, sync_policy=False)
            if self.store.get_active(*scope) == active:
                self.store.finish_active(*scope, active)
        except Exception as exc:
            raise AbortError("Unable to close skill retry scope") from exc

    async def on_user_message(self, ctx: AgentCallbackContext) -> None:
        # Core inserts its retry notice directly, without admitting a new user input.
        self._finish_empty_retry(ctx)

    async def after_invoke(self, ctx: AgentCallbackContext) -> None:
        try:
            self._finish_empty_retry(ctx)
        finally:
            await super().after_invoke(ctx)

    async def before_model_call(self, ctx):
        ctx.extra.pop(_MODEL_SCOPE, None)
        bind_skill_history(ctx, {})
        if not self._feature_enabled() or self._preserve_legacy_scene():
            return
        self._bind_session_files(ctx, sync_policy=False)
        scope = self.resolve_scope(ctx)
        active = self.store.get_active(*scope) if scope else None
        if active is not None:
            original_tools = ctx.inputs.tools
            aliases = mark_step_tools(ctx.inputs, active.skill_name)
            bind_skill_history(ctx, aliases)
            ctx.extra[_MODEL_SCOPE] = (scope, active, aliases, original_tools)

    async def after_model_call(self, ctx):
        state = ctx.extra.pop(_MODEL_SCOPE, None)
        # Core also sends AFTER_MODEL_CALL for failed attempts before a retry.
        # Only a completed model response can end the current execution.
        if state is None:
            return
        bind_skill_history(ctx, {})
        scope, active, aliases, original_tools = state
        ctx.inputs.tools = original_tools
        if getattr(ctx, "exception", None) is not None or ctx.inputs.response is None:
            return
        try:
            calls = getattr(ctx.inputs.response, "tool_calls", None)
            self._bind_session_files(ctx, sync_policy=False)
            if calls and (self.resolve_scope(ctx) != scope or self.store.get_active(*scope) != active):
                raise RuntimeError("Skill grant changed during model call")
            # Core decides whether to retry an empty answer after this callback.
            # Defer cleanup until the retry responds, new input arrives or the invoke ends.
            content = getattr(ctx.inputs.response, "content", None)
            if not calls and isinstance(content, str) and not content.strip():
                ctx.extra[_EMPTY_RETRY] = (scope, active)
                return
            ctx.extra.pop(_EMPTY_RETRY, None)
            if ends_skill_step_batch(calls, aliases, ctx.extra, tools=original_tools):
                self.store.finish_active(*scope, active)
        except Exception as exc:
            raise AbortError("Unable to verify skill step scope") from exc

    async def before_tool_call(self, ctx):
        self._approval_stream_session = ctx.session
        self._bind_session_files(ctx)
        if unscoped_call(ctx):
            message = self._unscoped_step_hint.format(tool=step_alias(ctx.inputs.tool_name))
            self._apply_decision(ctx, ctx.inputs.tool_call, ctx.inputs.tool_name, self.reject(tool_result=message))
            return
        # The engine may still contain the last tool's overlay. Gate DENY checks
        # must always evaluate the freshly installed baseline, not that overlay.
        if self._engine is not None:
            self._engine.update_config(self._base_effective_config(self._invoke_session_id(ctx)))
        return await super().before_tool_call(ctx)

    async def after_tool_call(self, ctx):
        self._bind_session_files(ctx, sync_policy=False)
        await super().after_tool_call(ctx)
        reason = ctx.extra.pop("_cron_skill_denial", None)
        if reason:
            # Finish after the skipped tool has a result, before a model can retry via another tool.
            ctx.request_force_finish({"output": reason, "result_type": "answer"})
