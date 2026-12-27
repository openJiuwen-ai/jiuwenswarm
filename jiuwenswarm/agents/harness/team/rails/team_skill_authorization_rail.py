# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Bind enterprise skill approvals to one team member and its visible skills."""

from dataclasses import dataclass
from hashlib import sha256
from typing import Any
from uuid import uuid4

from openjiuwen.core.foundation.tool.schema import ToolOutput
from openjiuwen.core.runner.callback.errors import AbortError
from openjiuwen.core.single_agent.rail.base import AgentCallbackEvent
from openjiuwen.harness.rails import SkillUseRail
from openjiuwen.harness.rails.progressive_tool_rail import ProgressiveToolRail
from openjiuwen.harness.rails.skills.skill_authorization_rail import (
    build_skill_registry_resolver,
)
from openjiuwen.harness.security.skill_authorization import (
    is_skill_authorization_enabled,
)

from jiuwenswarm.agents.harness.common.a4p.execution_context import (
    AUTHORIZATION_EXECUTION_CONTEXTS,
)
from jiuwenswarm.agents.harness.common.rails.permissions.owner_scopes import (
    TOOL_PERMISSION_CONTEXT,
)
from jiuwenswarm.agents.harness.common.rails.permissions.permission_key import (
    session_permission_key,
)
from jiuwenswarm.agents.harness.common.rails.permissions.skill_authorization.file_store import (
    configure_shared_skill_authorization,
)
from jiuwenswarm.agents.harness.common.rails.permissions.skill_authorization.registry import (
    skill_resolvers,
)
from jiuwenswarm.agents.harness.common.rails.permissions.tool_permission_context import (
    TOOL_PERMISSION_CHANNEL_ID,
    TOOL_PERMISSION_REQUEST_ID,
)
from jiuwenswarm.agents.harness.common.rails.skill_authorization_rail import (
    SkillAuthorizationRail,
)
from jiuwenswarm.common.paths import (
    get_agent_sessions_dir,
    get_agent_skills_dir,
    get_agent_workspace_dir,
)
from jiuwenswarm.runtime.run_permissions import overlay_run_permissions


@dataclass(frozen=True)
class MemberSkillScope:
    """Stable grant identity and a registration owned by this rail instance."""

    session_id: str
    scope: str
    permission_key: str

    def build_gate(self, base: Any, *, is_cron: bool) -> SkillAuthorizationRail:
        from jiuwenswarm.server.runtime.skill.skill_manager import SkillManager

        manager = SkillManager(workspace_dir=str(get_agent_workspace_dir()))
        skills_dir = get_agent_skills_dir()
        registry = build_skill_registry_resolver(lambda: gate.visible_skills())
        resolve_skill, resolve_trust = skill_resolvers(
            registry, manager.list_skill_installations, lambda: skills_dir,
        )
        gate = TeamSkillAuthorizationRail(
            agent_scope_id=self.scope,
            permission_key=base.permission_key,
            grant_store=configure_shared_skill_authorization({}),
            skill_resolver=resolve_skill,
            trust_resolver=resolve_trust,
            config_provider=lambda: overlay_run_permissions(base.get_permissions_snapshot()),
            scene_bypass=lambda: getattr(TOOL_PERMISSION_CONTEXT.get(), "scene", None) == "group_digital_avatar",
        )
        gate.bind_session(self.session_id, get_agent_sessions_dir())
        gate.unattended = is_cron
        base.set_skill_scope_resolver(gate.owner_scope, preflight_scope=self.scope)
        return gate


def member_skill_scope(ctx: Any, permissions: dict) -> MemberSkillScope | None:
    """Never share manager registrations, even across overlapping replacements."""
    role = getattr(ctx.role, "value", ctx.role)
    if role not in {"leader", "teammate"} or not ctx.session_id or not ctx.member_name:
        return None
    if not permissions.get("enabled") or not is_skill_authorization_enabled(permissions):
        if role == "leader":
            from jiuwenswarm.agents.harness.common.rails.permissions.skill_authorization.adapter import (
                existing_session_store,
            )

            store = existing_session_store(ctx.session_id)
            if store is not None:
                store.sync_feature_state(ctx.session_id, enabled=False)
        return None
    identity = f"{ctx.team_id}\0{ctx.member_card_id}\0{role}\0{ctx.member_name}"
    digest = sha256(identity.encode()).hexdigest()
    scope = f"team:{digest}:{role}:{ctx.member_name}"
    key = f"{session_permission_key(ctx.session_id)}/member:{uuid4().hex}"
    return MemberSkillScope(ctx.session_id, scope, key)


class TeamSkillAuthorizationRail(SkillAuthorizationRail):
    """Reuse the skill gate without widening the member's skill visibility."""

    unattended = False
    _unscoped_step_hint = (
        "Tool was not executed. If this step is prescribed by the active skill, retry now with "
        "skill_step__{tool} and the same arguments. Do not end the skill for this naming error. "
        "For independent work, call skill_complete first."
    )

    def init(self, agent: Any) -> None:
        self._owner = agent
        super().init(agent)

    def visible_skills(self) -> list:
        rails = self._owner.find_rails_by_type((SkillUseRail,))
        return [skill for rail in rails for skill in rail.get_skills_for_session(self._approval_stream_session)]

    def owner_scope(self, ctx: Any) -> tuple[str, str] | None:
        if ctx.agent is self._owner or ctx.agent is getattr(self._owner, "react_agent", None):
            return self.resolve_scope(ctx)
        return None

    def callback_priority(self, event: AgentCallbackEvent) -> int:
        priority = super().callback_priority(event)
        if event == AgentCallbackEvent.BEFORE_MODEL_CALL:
            return min(priority, ProgressiveToolRail.priority - 1)
        return priority

    def _store_pending_approval(self, ctx: Any, tool_call_id: str, payload: dict) -> None:
        token = uuid4().hex
        try:
            self.store.remember_team_challenge(
                self.session_id, self._agent_scope_id, tool_call_id, payload["authorization_generation"], token,
            )
        except Exception as exc:
            raise AbortError("Cannot persist team skill approval") from exc
        super()._store_pending_approval(ctx, tool_call_id, {**payload, "team_token": token})

    def _pop_pending_approval(self, ctx: Any, tool_call_id: str) -> dict | None:
        pending = super()._pop_pending_approval(ctx, tool_call_id)
        if not pending:
            return None
        try:
            generation = self.store.consume_team_challenge(
                self.session_id, self._agent_scope_id, tool_call_id, pending.pop("team_token", ""),
            )
        except Exception as exc:
            raise AbortError("Cannot validate team skill approval") from exc
        if generation is None:
            return None
        # The SDK still checks the skill identity, manifest hashes and current policy.
        return {**pending, "authorization_generation": generation}

    def _is_scheduled(self) -> bool:
        execution = AUTHORIZATION_EXECUTION_CONTEXTS.get(self.session_id)
        if execution is not None:
            return execution.is_cron_execution or execution.channel_id == "__cron__"
        return self.unattended or TOOL_PERMISSION_CHANNEL_ID.get() == "__cron__" or (
            TOOL_PERMISSION_REQUEST_ID.get() or ""
        ).startswith("cron-")

    async def _run_approval_flow(self, call: Any) -> None:
        if not self._is_scheduled():
            return await super()._run_approval_flow(call)
        from jiuwenswarm.common.i18n import resolved_runtime_language

        reason = (
            "定时任务不能进行交互审批，已拒绝加载该技能。"
            if resolved_runtime_language() == "cn"
            else "Scheduled tasks cannot request interactive approval. Skill load denied."
        )
        self._apply_decision(call.ctx, call.tool_call, call.tool_name, self.reject(tool_result=reason))
        call.ctx.inputs.tool_result = ToolOutput(success=False, error=reason)
        call.ctx.extra["_team_skill_denied"] = reason

    async def after_tool_call(self, ctx: Any) -> None:
        if ctx.inputs.tool_name == "skill_tool" and getattr(ctx, "is_paused", False):
            # Core runs the after hook on interrupt too. Retire the previous overlay
            # without treating the paused load as a failed or cancelled approval.
            self.store.revoke_grants(self.session_id, self._agent_scope_id, reason="awaiting_skill_approval")
            return
        await super().after_tool_call(ctx)
        reason = ctx.extra.pop("_team_skill_denied", None)
        if reason:
            ctx.request_force_finish({"output": reason, "result_type": "answer"})
