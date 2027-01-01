# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Prompt and candidate lifecycle rail for Symphony orchestration."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import threading
from copy import copy
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Callable
from uuid import uuid4

from openjiuwen.core.foundation.llm import ToolMessage
from openjiuwen.core.session.interaction.interactive_input import InteractiveInput
from openjiuwen.core.single_agent.ability_manager import AbilityExecutionError
from openjiuwen.core.single_agent.interrupt.exception import ToolInterruptException
from openjiuwen.core.single_agent.interrupt.state import INTERRUPTION_KEY, pending_interrupts
from openjiuwen.core.single_agent.rail.base import (
    AgentCallbackContext,
    ModelCallInputs,
    ToolCallInputs,
)
from openjiuwen.harness.prompts import PromptSection
from openjiuwen.harness.prompts.prompt_attachment_manager import PromptAttachmentContextWriter, PromptAttachmentKind
from openjiuwen.harness.rails.base import DeepAgentRail

from jiuwenswarm.agents.harness.common.prompt.priority_registry import (
    SystemPromptPriority,
)
from jiuwenswarm.runtime.symphony.llm import (
    SYMPHONY_LLM_CONFIG_REF_KEY,
    bind_request_llm_config,
    reset_request_llm_config,
)
from jiuwenswarm.runtime.symphony.planning_inputs import DISPATCH_GRAPH_ATTR, PLANNING_INPUTS_ATTR
from jiuwenswarm.agents.harness.common.rails.ask_user_disposition import (
    CANCELLED as ASK_USER_CANCELLED,
    LEGACY_MARKERS as ASK_USER_LEGACY_MARKERS,
    SKIPPED as ASK_USER_SKIPPED,
)
from jiuwenswarm.agents.harness.common.rails.execution_guard.circuit_breaker_rail import ToolResultErrorDetector
from jiuwenswarm.agents.harness.common.rails.permissions.root_context import extract_permission_user_content
from jiuwenswarm.agents.harness.common.tools.symphony_toolkits import (
    PREPARED_ROUTE_ATTR,
    ROUTE_REQUEST_ID_ATTR,
    prepare_experience_route,
)
from jiuwenswarm.common.i18n import resolved_runtime_language, t
from .expert_task_plan import ExpertTaskPlan, TASK_PLAN_PROVIDER
from .skillpack_route import COMPOSE_CHOICE, PackRoute, SkillPackRouter, direct_route_mode

logger = logging.getLogger(__name__)

_ConfigBaseProvider = dict[str, Any] | Callable[[], dict[str, Any] | None] | None
_EXPERT_DOMAIN_HINTS_MAX_CHARS = 160
_SHORTLIST_EXTRA_KEY = "symphony_candidate_skill_ids"
_GRAPH_BUILD_TIMEOUT_EXTRA_KEY = "symphony_graph_build_timeout"
_REQUEST_LLM_TOKEN_ATTR = "_symphony_request_llm_config_token"
_GRAPH_TOOL_NAMES = frozenset(
    {
        "symphony_compose_graph",
        "symphony_refresh_graph",
    }
)
_ABILITY_MANAGER_TIMEOUT_PATTERN = re.compile(
    r"Tool '([^']+)' (?:execution failed: )?timed out after ([0-9]+(?:\.[0-9]+)?)s\.?"
)

_MANUAL_GRAPH_BUILD_CONTENT = {
    "cn": (
        "技能较多时，技能图谱构建时间可能较长，本次会话内构建已超时。请前往「我的技能」>「技能图谱」，"
        "点击「增量构建」并等待构建完成；完成后请重新发送任务。为避免再次超时，本轮不会重复调用图谱构建。"
    ),
    "en": (
        "With many skills, building the Skill Graph can take a while and timed out in this session. "
        "Go to My Skills > Skill Graph, click Incremental Build, and wait for it to finish; then resend your task. "
        "To avoid another timeout, this round will not call the graph-building tools again."
    ),
}

_GRAPH_PREPARING_CONTENT = {
    "cn": (
        "技能图谱正在构建，请等待页面构建完成后重新发送任务。本轮不会重复调用图谱工具。"
    ),
    "en": (
        "The Skill Graph is currently being built. Wait for the build to finish, "
        "then resend your task. This round will not call the graph tools again."
    ),
}

_INVOKE_ROUTE_KEY = "_symphony_orchestration_route"
_PACK_RESUME_GUARD_KEY = "_skillpack_direct_route_pending"
_PACK_DECLINE_ANSWERS = frozenset({
    COMPOSE_CHOICE,
    # Bare sentinels + legacy InteractionPrompt skip/cancel phrases.
    ASK_USER_SKIPPED,
    ASK_USER_CANCELLED,
    *ASK_USER_LEGACY_MARKERS,
})
_PACK_CHOICE_QUESTIONS = frozenset({
    "本地 SkillPack 可以完成该任务，请选择使用方式。",
    "本地 SkillPack 可以完成该任务，请确认是否使用。",
    "SkillPack 或成员状态已变化，请重新选择。",
})
_NO_PENDING_PACK_GUIDANCE = (
    "No SkillPack confirmation is pending for this request. Historical Pack selections, "
    "confirmation questions and state-change messages belong to earlier requests, not this one. "
    "Do not repeat a SkillPack reuse or reselection question. Continue the current ordinary task; "
    "ask only genuine task clarifications when needed. A read-only Pack summary is not execution "
    "authority. The user may explicitly select a Pack in a new message."
)


def _expert_domain_examples() -> str:
    """Keep complete domain names within the character budget, including separators."""
    hints = ""
    for value in re.split(r"[,，、]", os.getenv("SYMPHONY_EXPERT_DOMAIN_HINTS", "")):
        domain = " ".join(value.split())
        if not domain:
            continue
        candidate = f"{hints}, {domain}" if hints else domain
        if len(candidate) > _EXPERT_DOMAIN_HINTS_MAX_CHARS:
            break
        hints = candidate
    return f"\n  Examples of specialist domains include {hints}." if hints else ""


@dataclass(frozen=True)
class _InvokeScope:
    """Route shared by the outer DeepAgent and its inner ReActAgent."""

    session_id: str
    capture_mode: str
    owner_id: str


@dataclass(frozen=True)
class _PausedInvokeKey:
    """Identity of the host interaction that paused this invocation."""

    scope: _InvokeScope
    component_id: str


@dataclass
class _SymphonyInvokeState:
    """Request-scoped plans and SkillPack state for the active host invocation."""

    scope: _InvokeScope
    original_query: str
    answers: list[str] = field(default_factory=list)
    generation: int = 0
    valid: bool = True
    route_token: str = ""
    # The per-invoke callback token rotates on a valid resume. Core's decision belongs to the original request.
    routing_request_id: str = ""
    preflight_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    wait_for_replanning: bool = False
    prepared_route: Any = None
    ordinary_route: dict[str, Any] | None = None
    pack_route_checked: bool = False
    pack_route_declined: bool = False
    pack_route: PackRoute | None = None
    expert_plans: dict[str, ExpertTaskPlan] = field(default_factory=dict)

    @property
    def routing_query(self) -> str:
        """Match the user-authored query passed to compose without changing the full dispatch request."""
        return extract_permission_user_content(self.original_query) or self.original_query


class SymphonyOrchestrationRail(DeepAgentRail):
    """Manage Symphony guidance, candidate injection, and viewed Skills."""

    priority = 98
    SECTION_NAME = "symphony_orchestration"
    ATTACHMENT_NAME = "skills.skillpack_status"
    SECTION_PRIORITY = SystemPromptPriority.SYMPHONY
    COMPOSE_TOOL_NAME = "symphony_compose_graph"

    def __init__(
        self, *, config_base: _ConfigBaseProvider = None,
        skillpack_router: SkillPackRouter | None = None,
        automatic_skillpack_enabled: Callable[[], bool] | None = None,
        enable_expert_task_dispatch: bool = False,
        compact: bool = False,
    ) -> None:
        super().__init__()
        self._compact = compact
        self._config_base = config_base
        self._skillpack_router = skillpack_router
        self._automatic_skillpack_enabled = automatic_skillpack_enabled
        self._enable_expert_task_dispatch = enable_expert_task_dispatch
        self._agent = None
        self.system_prompt_builder = None
        self._paused_states: dict[_PausedInvokeKey, _SymphonyInvokeState] = {}
        self._active_states: dict[_InvokeScope, _SymphonyInvokeState] = {}
        self._active_route_states: dict[str, _SymphonyInvokeState] = {}
        self._outer_states: dict[int, _SymphonyInvokeState] = {}
        self._scope_generations: dict[_InvokeScope, int] = {}
        self._quarantined_scopes: dict[_InvokeScope, set[int]] = {}
        self._paused_states_lock = threading.RLock()

    def init(self, agent: Any) -> None:
        self._agent = agent
        self.system_prompt_builder = getattr(agent, "system_prompt_builder", None)

    def fork_for_agent(self) -> SymphonyOrchestrationRail:
        return SymphonyOrchestrationRail(
            config_base=self._config_base,
            skillpack_router=self._skillpack_router,
            automatic_skillpack_enabled=self._automatic_skillpack_enabled,
        )

    def uninit(self, agent: Any) -> None:
        _ = agent
        try:
            if self.system_prompt_builder is not None:
                self.system_prompt_builder.remove_section(self.SECTION_NAME)
        finally:
            # A rail can outlive an adapter reconfiguration.  Never attach an
            # answer from that later adapter to an old paused invocation.
            with self._paused_states_lock:
                for state in self._active_states.values():
                    state.valid = False
                for state in self._paused_states.values():
                    state.valid = False
                for state in self._outer_states.values():
                    state.valid = False
                self._paused_states.clear()
                self._active_states.clear()
                self._active_route_states.clear()
                self._outer_states.clear()
                self._quarantined_scopes.clear()
                self._scope_generations.clear()
            self.system_prompt_builder = None
            self._agent = None

    async def before_invoke(self, ctx: AgentCallbackContext) -> None:
        """Claim one explicit InteractiveInput response, or start fresh."""

        scope = self._scope_for_ctx(ctx)
        if scope is None:
            return
        inputs = getattr(ctx, "inputs", None)
        query = getattr(inputs, "query", None)
        route_token = self._bind_outer_route(ctx)
        if route_token is None:
            return
        if isinstance(query, str):
            self._save_pack_resume_guard(ctx, scope, pending=False)
        answers_by_call = self._resume_answers(ctx, query)
        resumed = self._claim_paused_state(scope, answers_by_call, id(ctx), route_token)
        if resumed is not None:
            if resumed.pack_route is not None:
                await self._resume_pack_choice(resumed, answers_by_call)
                if resumed.pack_route_declined:
                    self._save_pack_resume_guard(ctx, scope, pending=False)
                return
            self._remember_resume_answers(resumed, answers_by_call)
            for plan in resumed.expert_plans.values():
                plan.request = self._resume_query(resumed)
            return

        # A normal new turn, an invalid response, or an ambiguous response
        # must never inherit an old compose plan from this scope.
        with self._paused_states_lock:
            if self._begin_conflict_quarantine_locked(scope, id(ctx)):
                state = _SymphonyInvokeState(
                    scope=scope,
                    original_query=query if isinstance(query, str) else "",
                    valid=False,
                    route_token=route_token,
                )
                self._outer_states[id(ctx)] = state
                return
            generation = self._invalidate_scope_locked(scope)
            state = _SymphonyInvokeState(
                scope=scope,
                original_query=query if isinstance(query, str) else "",
                generation=generation,
                route_token=route_token,
                routing_request_id=route_token,
            )
            if self._has_pack_resume_guard(ctx, scope):
                # The checkpoint can survive an adapter/process replacement,
                # while the request's trusted token cannot. Never reconstruct
                # that authority from an answer or reopen the composer.
                state.pack_route_checked = True
                state.pack_route = PackRoute(blocked=True)
            self._active_states[scope] = state
            self._active_route_states[route_token] = state
            self._outer_states[id(ctx)] = state

    async def after_invoke(self, ctx: AgentCallbackContext) -> None:
        """Retain dispatch or SkillPack state across a matching host interruption."""
        manager = getattr(self._agent, "prompt_attachment_manager", None)
        if self._compact and manager is not None and ctx.session is not None:
            await self._clear_guidance_attachment(manager.bind_context(ctx))

        outer_context_id = id(ctx)
        with self._paused_states_lock:
            state = self._outer_states.pop(outer_context_id, None)
        if state is None:
            return
        scope = state.scope
        try:
            result = getattr(getattr(ctx, "inputs", None), "result", None)
            if self._is_cancelled_or_error_result(result):
                self._save_pack_resume_guard(ctx, scope, pending=False)
                self._invalidate_state_scope(state)
                return
            component_ids = self._interrupt_component_ids(result)
            has_route = state.pack_route is not None or state.prepared_route is not None
            if not component_ids or (not has_route and not state.expert_plans):
                self._save_pack_resume_guard(ctx, scope, pending=False)
                self._remove_active_state(state)
                return
            if state.pack_route is not None:
                self._save_pack_resume_guard(ctx, scope, pending=True)
            self._pause_state(state, component_ids)
        finally:
            with self._paused_states_lock:
                self._finish_quarantine_locked(scope, outer_context_id)
                self._cleanup_scope_generation_locked(scope)

    async def before_model_call(self, ctx: AgentCallbackContext) -> None:
        await self._prepare_pack_route(ctx)
        state = self._active_state_for_ctx(ctx)
        if state is not None:
            state.wait_for_replanning = False
        if await self._sync_pack_route(ctx):
            return
        self._remove_graph_tools_after_timeout(ctx)
        await self._sync_orchestration_guidance(ctx)

    async def before_tool_call(self, ctx: AgentCallbackContext) -> None:
        if await self._guard_pack_route(ctx):
            return
        self._bind_request_model(ctx)
        self._bind_prepared_route(ctx)
        self._inject_shortlisted_candidates(ctx)
        if (
            self._enable_expert_task_dispatch
            and isinstance(ctx.inputs, ToolCallInputs)
            and self._tool_name(ctx.inputs) == "task_tool"
        ):
            setattr(ctx, TASK_PLAN_PROVIDER, self._expert_plan_for_ctx)

    def _expert_plan_for_ctx(self, ctx: AgentCallbackContext, plan_id: str) -> ExpertTaskPlan | None:
        state = self._active_state_for_ctx(ctx)
        if state is None or state.scope.capture_mode != "agent":
            return None
        if not self._orchestration_enabled():
            return None
        return state.expert_plans.get(plan_id)

    async def after_tool_call(self, ctx: AgentCallbackContext) -> None:
        try:
            self._remember_pack_root(ctx)
            await self._record_pack_outcome(ctx)
            self._remember_expert_plan(ctx)
            self._terminate_structured_graph_preparing(ctx)
            self._terminate_structured_graph_build_timeout(ctx)
            self._remember_successful_skill_view(ctx)
        finally:
            self._serialize_tool_call_arguments(ctx)
            self._reset_request_model(ctx)

    async def on_tool_exception(self, ctx: AgentCallbackContext) -> None:
        """Turn the outer AbilityManager timeout into the same terminal result."""
        try:
            await self._record_pack_outcome(ctx)
            if not self._is_graph_tool_call(ctx) or not self._is_outer_graph_timeout(ctx):
                return
            self._terminate_graph_build_timeout(ctx, self._outer_timeout_payload(ctx))
        finally:
            self._serialize_tool_call_arguments(ctx)
            self._reset_request_model(ctx)

    async def _prepare_pack_route(self, ctx: AgentCallbackContext) -> None:
        state = self._active_state_for_ctx(ctx)
        router = self._skillpack_router
        if state is None or router is None or state.scope.capture_mode != "agent":
            return
        async with state.preflight_lock:
            if state.pack_route_checked or self._active_state_for_ctx(ctx) is not state:
                return
            state.pack_route_checked = True
            raw_selected = self._runtime_extra(ctx).get("skills", [])
            selected = list(dict.fromkeys(
                value for value in raw_selected if isinstance(value, str) and value
            )) if isinstance(raw_selected, list) else []
            route = None
            if selected:
                route = await router.choose(state.original_query, selected, mode=self._direct_route_mode())
            elif state.original_query and self._direct_route_mode() != "off":
                route = await self._prepare_automatic_pack(ctx, state, router)
            if route is not None and self._active_state_for_ctx(ctx) is state:
                state.pack_route = route
                self._save_pack_resume_guard(ctx, state.scope, pending=True)

    async def _prepare_automatic_pack(
        self, ctx: AgentCallbackContext, state: _SymphonyInvokeState, router: SkillPackRouter,
    ) -> PackRoute | None:
        route = await router.recall(state.routing_query, session=ctx.session)
        if route is None or self._active_state_for_ctx(ctx) is not state or self._direct_route_mode() == "off":
            return None
        identifier = await self._prepare_decision(ctx, state, router, route.experience_metadata())
        if not identifier or self._active_state_for_ctx(ctx) is not state:
            return None
        if not any(candidate["id"] == identifier for candidate in route.candidates):
            return None
        try:
            if (await router.confirm(route, identifier, source="compose_experience")
                    and self._automatic_pack_available(ctx, route, router)):
                return route
        except Exception:
            logger.warning("SkillPack validation failed before execution", exc_info=True)
        # Never substitute another Pack after the model's selected closure changed.
        await self._prepare_decision(ctx, state, router, [], reconsiderations=1)
        return None

    async def _prepare_decision(
        self, ctx: AgentCallbackContext, state: _SymphonyInvokeState, router: SkillPackRouter,
        experiences: list[dict[str, Any]], *, reconsiderations: int = 0,
    ) -> str | None:
        """Only keep Core's private continuation on this invocation; never expose it to tools as input."""
        if self._active_state_for_ctx(ctx) is not state:
            return None
        try:
            payload = await prepare_experience_route(
                ctx, agent=self._agent or ctx.agent, query=state.routing_query, experiences=experiences,
                request_id=state.routing_request_id, model_reference=self._request_model_reference(ctx),
                model_provider=router.model, reconsiderations=reconsiderations,
            )
        except Exception:
            logger.warning("Symphony automatic routing unavailable; continuing ordinary planning", exc_info=True)
            return None
        if self._active_state_for_ctx(ctx) is not state or not isinstance(payload, Mapping):
            return None
        if payload.get("success") is False or payload.get("planned_graph") is not None:
            return None
        decision = payload.get("execution_route")
        request_id = state.routing_request_id
        if not isinstance(decision, dict) or decision.get("request_id", request_id) != request_id:
            return None
        if decision.get("strategy") == "compose_experience":
            conflicting_fields = ("missing_inputs", "skill_ids", "tool_ids", "expert_ids")
            if (experiences and decision.get("requires_planning") is False
                    and not any(decision.get(key) for key in conflicting_fields)):
                return decision.get("experience_id")
            return None
        if not isinstance(decision.get("requires_planning"), bool):
            return None
        state.prepared_route = payload.get("_prepared_route")
        state.ordinary_route = decision
        return None

    def _automatic_pack_available(
        self, ctx: AgentCallbackContext, route: PackRoute, router: SkillPackRouter,
    ) -> bool:
        # Discovery controls admission. Once the root has loaded, only live closure and session checks apply.
        if route.token is None or (not route.root_loaded and self._direct_route_mode() == "off"):
            return False
        names = {route.token.pack_id, *route.token.allowed_member_ids}
        visible = router.visible_ids(ctx.session, names)
        return visible is None or names <= visible

    def _bind_prepared_route(self, ctx: AgentCallbackContext) -> None:
        if not self._is_compose_tool_call(ctx):
            return
        state = self._active_state_for_ctx(ctx)
        if state is None or state.scope.capture_mode != "agent":
            return
        state.ordinary_route = None
        if self._tool_args(ctx.inputs).get("type", "auto") == "auto":
            setattr(ctx, ROUTE_REQUEST_ID_ATTR, state.routing_request_id)
            if state.prepared_route is not None:
                setattr(ctx, PREPARED_ROUTE_ATTR, state.prepared_route)

    @staticmethod
    def _pack_guard_scope(scope: _InvokeScope) -> str:
        return json.dumps([scope.session_id, scope.capture_mode, scope.owner_id])

    @classmethod
    def _has_pack_resume_guard(cls, ctx: AgentCallbackContext, scope: _InvokeScope) -> bool:
        read = getattr(ctx.session, "get_state", None)
        stored = read(_PACK_RESUME_GUARD_KEY) if callable(read) else None
        return isinstance(stored, dict) and stored.get(cls._pack_guard_scope(scope)) is True

    @classmethod
    def _save_pack_resume_guard(
        cls, ctx: AgentCallbackContext, scope: _InvokeScope, *, pending: bool,
    ) -> None:
        read = getattr(ctx.session, "get_state", None)
        write = getattr(ctx.session, "update_state", None)
        if not callable(read) or not callable(write):
            return
        stored = read(_PACK_RESUME_GUARD_KEY)
        guards = dict(stored) if isinstance(stored, dict) else {}
        key = cls._pack_guard_scope(scope)
        # Core Session recursively merges nested dictionaries. Omitting a key
        # from a copied map would retain its old True value after completion.
        guards[key] = pending
        # Persist only a rejection marker, never an authorization token. The
        # outer agent saves Session state after after_invoke, including pauses.
        write({_PACK_RESUME_GUARD_KEY: guards})

    async def _resume_pack_choice(self, state: _SymphonyInvokeState, answers_by_call: Mapping[str, Any]) -> None:
        route = state.pack_route
        router = self._skillpack_router
        if route is None or router is None:
            return
        if route.token is not None or route.declined:
            return
        # Only the exact interrupt claimed by the existing session/owner route
        # can supply a choice. Tool arguments and model text never mint tokens.
        payload = next(iter(answers_by_call.values()), {})
        answers = payload.get("answers") if isinstance(payload, Mapping) else None
        answer = answers.get(route.question) if isinstance(answers, Mapping) else None
        answer = answer.strip() if isinstance(answer, str) else answer
        if isinstance(answer, str) and answer in _PACK_DECLINE_ANSWERS:
            route.declined = True
            state.pack_route_declined = True
            state.pack_route = None
            return
        if route.blocked or route.source != "explicit_picker":
            return
        for candidate in route.candidates:
            if answer == f"使用 {candidate['id']}":
                try:
                    await router.confirm(route, candidate["id"], source=route.source)
                except Exception:
                    route.blocked = True
                return
        # An unrelated or free-form response cannot accidentally confirm a Pack.
        route.confirmation_call_id = ""

    def _direct_route_mode(self) -> str:
        try:
            if self._automatic_skillpack_enabled is None:
                return direct_route_mode(self._resolve_config_base())
            return "auto" if self._automatic_skillpack_enabled() is True else "off"
        except Exception:
            # A settings read failure must not enable an automatic route.
            return "off"

    async def _reconsider_stale_pack(
        self, ctx: AgentCallbackContext, state: _SymphonyInvokeState, route: PackRoute,
    ) -> None:
        """A stale automatic decision can return to ordinary planning only before the root read."""
        route.blocked = True
        if route.source != "compose_experience" or any((route.root_started, route.root_loaded, route.member_started)):
            return
        async with state.preflight_lock:
            if self._active_state_for_ctx(ctx) is not state or state.pack_route is not route:
                return
            state.wait_for_replanning = isinstance(ctx.inputs, ToolCallInputs)
            state.pack_route = None
            self._save_pack_resume_guard(ctx, state.scope, pending=False)
            if self._skillpack_router is not None:
                await self._prepare_decision(ctx, state, self._skillpack_router, [], reconsiderations=1)

    async def _sync_pack_route(self, ctx: AgentCallbackContext) -> bool:
        state = self._active_state_for_ctx(ctx)
        route = state.pack_route if state is not None else None
        if route is None:
            return False
        token = route.token
        pending_auto = token is not None and route.source == "compose_experience" and not route.root_loaded
        if pending_auto and self._direct_route_mode() == "off":
            await self._reconsider_stale_pack(ctx, state, route)
            if state.pack_route is None:
                return False
        if token is None and route.source == "explicit_picker":
            guidance = (
                "A local SkillPack selection is pending. Do not execute any task actions. "
                "Call ask_user with this exact question before continuing:\n"
                + json.dumps(route.ask_args(), ensure_ascii=False)
            )
            allowed_tools = {"ask_user"}
        elif token is not None:
            language = resolved_runtime_language()
            selection = (
                t("symphony.pack.automatic", language=language, pack=repr(token.pack_id))
                if route.source == "compose_experience" else
                t("symphony.pack.manual", language=language, pack=repr(token.pack_id))
            )
            execution = t("symphony.pack.execute", language=language, members=list(token.allowed_member_ids))
            guidance = f"{selection} {execution}"
            allowed_tools = None
        else:
            route.blocked = True
        if route.blocked:
            guidance = (
                "SkillPack state changed or validation failed. Stop this request and tell the user "
                "to reselect it in a new message. Do not call tools, execute or recompose."
            )
            allowed_tools = set()
            # This is a deterministic safety outcome, not another model task.
            # A tool-less model turn with old tool history can emit textual
            # pseudo-calls (e.g. DSML) instead of reporting the stop correctly.
            ctx.request_force_finish({"output": self._pack_stop_message(route), "result_type": "answer"})
        if isinstance(ctx.inputs, ModelCallInputs) and ctx.inputs.tools:
            filtered_tools = []
            for tool in ctx.inputs.tools:
                tool_name = self._model_tool_name(tool)
                if tool_name in _GRAPH_TOOL_NAMES:
                    continue
                if allowed_tools is not None and tool_name not in allowed_tools:
                    continue
                filtered_tools.append(tool)
            ctx.inputs.tools = filtered_tools
        await self._write_guidance(ctx, guidance)
        return True

    @staticmethod
    def _pack_stop_message(route: PackRoute) -> str:
        """Report verified file receipts and failure codes without raw content or tool arguments."""
        from jiuwenswarm.common.i18n import resolved_turn_language

        language = resolved_turn_language()
        if route.execution_failed:
            output = t("symphony.pack.execution_failed", language=language)
        else:
            output = t("symphony.pack.state_changed", language=language)
        if route.stopped_at:
            output += t("symphony.pack.stopped_at", language=language, step=route.stopped_at)
        if route.failure_code:
            output += t("symphony.pack.failure_code", language=language, reason=route.failure_code)
        if route.completed_calls:
            calls = ", ".join(route.completed_calls[-12:])
            output += t("symphony.pack.completed_calls", language=language, calls=calls)
        if route.written_files:
            files = ", ".join(f"`{path}`" for path in route.written_files)
            output += t("symphony.pack.written_files", language=language, files=files)
        return output

    async def _pack_is_current(self, ctx: AgentCallbackContext, route: PackRoute) -> bool:
        router = self._skillpack_router
        try:
            if router is None or not await router.is_current(route):
                return False
            return route.source != "compose_experience" or self._automatic_pack_available(ctx, route, router)
        except Exception:
            route.blocked = True
            logger.warning("skillpack.route inventory_validation_failed", exc_info=True)
            return False

    async def _guard_pack_route(self, ctx: AgentCallbackContext) -> bool:
        if not isinstance(ctx.inputs, ToolCallInputs):
            return False
        state = self._active_state_for_ctx(ctx)
        route = state.pack_route if state is not None else None
        if state is not None and state.wait_for_replanning:
            self._skip_tool(ctx, {"success": False, "reason": "skillpack_state_changed", "retryable": False})
            return True
        if route is None:
            if self._guard_stale_pack_choice(ctx, state):
                return True
            return await self._guard_unconfirmed_pack_read(ctx, state)
        name = self._tool_name(ctx.inputs)
        if route.token is not None and self._guard_stale_pack_choice(ctx, state):
            return True
        reason = ""
        if route.blocked:
            reason = "skillpack_execution_failed" if route.execution_failed else "skillpack_state_changed"
        elif route.token is None:
            if name == "ask_user":
                args = route.ask_args()
                ctx.inputs.tool_args = args
                if ctx.inputs.tool_call is not None:
                    ctx.inputs.tool_call.arguments = args
                    route.confirmation_call_id = str(ctx.inputs.tool_call.id or "")
                return True
            reason = "skillpack_confirmation_required"
        elif name in _GRAPH_TOOL_NAMES:
            reason = "skillpack_recomposition_forbidden"
        else:
            current = await self._pack_is_current(ctx, route)
            # Another parallel validation can stop this request while our
            # inventory check is awaiting I/O. Its later success cannot reopen it.
            if self._active_state_for_ctx(ctx) is not state or state.pack_route is not route:
                reason = "skillpack_state_changed"
            elif not current or route.blocked:
                if not route.stopped_at and route.source == "compose_experience":
                    route.stopped_at = name
                await self._reconsider_stale_pack(ctx, state, route)
                reason = "skillpack_state_changed"
            elif name == "skill_tool":
                args = self._tool_args(ctx.inputs)
                skill_id = str(args.get("skill_name") or args.get("skillName") or "")
                if not route.root_loaded:
                    if skill_id != route.token.pack_id or not self._is_pack_root_file(args):
                        reason = "skillpack_root_required"
                    else:
                        route.root_started = True
                elif skill_id not in route.token.allowed_member_ids:
                    reason = "skillpack_member_not_allowed"
                else:
                    route.member_started = True
            elif not route.root_loaded and name != "ask_user":
                reason = "skillpack_root_required"
        if reason:
            self._skip_tool(ctx, {
                "success": False, "reason": reason, "retryable": False,
                "detail": (
                    t("symphony.pack.replan", language=resolved_runtime_language())
                    if state.wait_for_replanning else
                    t("symphony.pack.keep_scope", language=resolved_runtime_language())
                ),
            })
            return True
        if route.source == "compose_experience" and name != "ask_user":
            setattr(ctx, "_symphony_pack_execution", route)
        return False

    async def _record_pack_outcome(self, ctx: AgentCallbackContext) -> None:
        route = getattr(ctx, "_symphony_pack_execution", None)
        if route is None or not isinstance(ctx.inputs, ToolCallInputs):
            return
        delattr(ctx, "_symphony_pack_execution")
        error = ctx.exception
        causes = (error, getattr(error, "cause", None), getattr(error, "__cause__", None))
        if any(isinstance(item, ToolInterruptException) for item in causes):
            return
        name = self._tool_name(ctx.inputs)
        label = name
        if name == "skill_tool":
            args = self._tool_args(ctx.inputs)
            skill = args.get("skill_name") or args.get("skillName")
            if route.token and skill in (route.token.pack_id, *route.token.allowed_member_ids):
                label = f"skill_tool({skill})"
        failure_code = self._pack_failure_code(name, ctx.inputs.tool_result, error)
        if failure_code:
            if route.execution_failed:
                return
            route.execution_failed = True
            route.failure_code = failure_code
            route.blocked = True
            route.stopped_at = label
        else:
            # A file can already exist even if a concurrent call failed or the version changed.
            self._remember_written_file(route, name, ctx.inputs.tool_result)
            if route.blocked:
                return
            # Even the final call must be checked: there may be no further tool boundary.
            if await self._pack_is_current(ctx, route) and not route.blocked:
                route.completed_calls.append(label)
            else:
                route.blocked = True
                route.stopped_at = route.stopped_at or label

    @staticmethod
    def _remember_written_file(route: PackRoute, name: str, result: Any) -> None:
        if name not in {"write_file", "edit_file"} or not ToolResultErrorDetector.has_explicit_success(result):
            return
        data = result.get("data") if isinstance(result, Mapping) else getattr(result, "data", None)
        path = data.get("file_path") if isinstance(data, Mapping) else None
        if not isinstance(path, str) or not re.fullmatch(r"(?:[a-zA-Z]:)?[\w ./\\()\-]{1,512}", path):
            return
        if any(part.startswith(".") for part in re.split(r"[/\\]", path)):
            return
        if path not in route.written_files:
            route.written_files.append(path)
            del route.written_files[:-12]

    @staticmethod
    def _pack_failure_code(name: str, result: Any, error: BaseException | None) -> str:
        """Extract stable error codes without scanning stdout or disclosing arbitrary tool output."""
        if error is not None:
            for exc in (error, getattr(error, "cause", None), error.__cause__):
                if isinstance(exc, TimeoutError):
                    return "timeout"
                if isinstance(exc, PermissionError):
                    return "permission_denied"
            return "tool_exception"
        command = name in {"bash", "code", "cmd", "powershell", "mcp_exec_command"}
        if isinstance(result, str):
            text = result.lstrip()
            if text.startswith("[ERROR]:"):
                return "tool_error"
            if not command and not (name.startswith("mcp_") or name.endswith("_mcp")):
                return ""
            if text.startswith("[ERROR]"):
                return "tool_error"
        if command:
            # Some wrappers report a successful transport and put the process verdict in data.
            data = result.get("data") if isinstance(result, Mapping) else getattr(result, "data", None)
            for payload in (result, data):
                if not isinstance(payload, Mapping):
                    continue
                if payload.get("timed_out") is True:
                    return "timeout"
                code = payload.get("exit_code")
                if isinstance(code, int) and not isinstance(code, bool) and code != 0:
                    return f"exit_code={code}" if abs(code) < 2**32 else "nonzero_exit"
        return "tool_error" if ToolResultErrorDetector.has_error(result) else ""

    def _guard_stale_pack_choice(
        self, ctx: AgentCallbackContext, state: _SymphonyInvokeState | None,
    ) -> bool:
        """Old model-visible questions cannot create a new server-owned choice."""
        if state is None or state.scope.capture_mode != "agent":
            return False
        if not state.pack_route_checked or self._tool_name(ctx.inputs) != "ask_user":
            return False
        args = self._tool_args(ctx.inputs)
        questions = args.get("questions")
        if questions:
            if (not isinstance(questions, list) or len(questions) != 1
                    or not isinstance(questions[0], Mapping)):
                return False
            question = questions[0].get("question")
        else:
            question = args.get("query")
        if not isinstance(question, str):
            return False
        # The standard choice allows free text when there are many Pack options.
        question = question.partition("\n请输入一个选项：")[0]
        if question not in _PACK_CHOICE_QUESTIONS:
            return False
        self._skip_tool(ctx, {
            "success": False, "reason": "skillpack_no_pending_choice", "retryable": False,
            "detail": _NO_PENDING_PACK_GUIDANCE,
        })
        return True

    async def _guard_unconfirmed_pack_read(
        self, ctx: AgentCallbackContext, state: _SymphonyInvokeState | None,
    ) -> bool:
        """A model retrieving a Pack is not a user's choice to execute it."""
        router = self._skillpack_router
        if state is None or state.scope.capture_mode != "agent":
            return False
        if router is None or self._tool_name(ctx.inputs) != "skill_tool":
            return False
        args = self._tool_args(ctx.inputs)
        identifier = str(args.get("skill_name") or args.get("skillName") or "").strip()
        if not identifier:
            return False
        try:
            summary = await router.unconfirmed_pack_summary(identifier, session=ctx.session)
        except Exception:
            logger.warning(
                "skillpack.read_guard summary_unavailable skill=%s", identifier, exc_info=True,
            )
            summary = {
                "success": False, "reason": "skillpack_inventory_unavailable", "retryable": False,
                "detail": "Cannot verify the Skill type. Do not bypass this check through other file tools.",
            }
        if summary is None:
            return False
        if state.pack_route_declined:
            summary["detail"] = (
                "The user declined whole-Pack reuse in this request. This is a read-only summary. "
                "Do not ask the same confirmation again or load the Pack files through other tools. "
                "Continue ordinary planning with the individual member Skills, not this Pack as a Skill."
            )
        self._skip_tool(ctx, summary)
        return True

    def _remember_pack_root(self, ctx: AgentCallbackContext) -> None:
        if not isinstance(ctx.inputs, ToolCallInputs) or self._tool_name(ctx.inputs) != "skill_tool":
            return
        state = self._active_state_for_ctx(ctx)
        route = state.pack_route if state is not None else None
        if route is None or route.token is None or ctx.exception is not None:
            return
        result = ctx.inputs.tool_result
        success = result.get("success") if isinstance(result, dict) else getattr(result, "success", None)
        if success is not True:
            return
        args = self._tool_args(ctx.inputs)
        if ((args.get("skill_name") or args.get("skillName")) == route.token.pack_id
                and self._is_pack_root_file(args)):
            route.root_loaded = True

    @staticmethod
    def _is_pack_root_file(args: Mapping[str, Any]) -> bool:
        return str(args.get("relative_file_path") or "SKILL.md").strip() == "SKILL.md"

    def _remember_expert_plan(self, ctx: AgentCallbackContext) -> None:
        if not self._enable_expert_task_dispatch or not self._is_compose_tool_call(ctx):
            return
        state = self._active_state_for_ctx(ctx)
        if state is None or state.scope.capture_mode != "agent":
            return
        request = self._resume_query(state) or self._tool_args(ctx.inputs).get("query", "")
        result = ctx.inputs.tool_result
        dispatch_graph = getattr(ctx, DISPATCH_GRAPH_ATTR, None)
        if isinstance(result, dict) and "planned_graph" in result and isinstance(dispatch_graph, dict):
            result = {**result, "planned_graph": dispatch_graph}
        plan = ExpertTaskPlan.from_result(
            result, request, planning_inputs=getattr(ctx, PLANNING_INPUTS_ATTR, ()),
        )
        if plan is not None:
            state.expert_plans.setdefault(plan.id, plan)

    @staticmethod
    def _skip_tool(ctx: AgentCallbackContext, payload: dict[str, Any]) -> None:
        if not isinstance(ctx.inputs, ToolCallInputs):
            return
        ctx.inputs.tool_result = payload
        tool_call = ctx.inputs.tool_call
        tool_call_id = str(getattr(tool_call, "id", "") or "")
        if not tool_call_id and tool_call is not None:
            # AbilityManager consumes the marker by ID.  A provider may omit
            # one, but leaving it blank would make this safety rejection a
            # no-op.  Bind a fresh per-call ID instead of using the legacy
            # invocation-wide marker shared by parallel calls.
            tool_call_id = f"symphony-skip-{uuid4().hex}"
            tool_call.id = tool_call_id
        ctx.inputs.tool_msg = ToolMessage(
            content=json.dumps(payload, ensure_ascii=False),
            tool_call_id=tool_call_id,
        )
        if tool_call_id:
            ctx.extra.setdefault("_skip_tool_calls", {})[tool_call_id] = True

    @staticmethod
    def _serialize_tool_call_arguments(ctx: AgentCallbackContext) -> None:
        """Restore the model-message contract after Core executes dict args."""

        inputs = getattr(ctx, "inputs", None)
        tool_call = getattr(inputs, "tool_call", None)
        arguments = getattr(tool_call, "arguments", None)
        if tool_call is not None and isinstance(arguments, Mapping):
            tool_call.arguments = json.dumps(arguments, ensure_ascii=False)

    def _scope_for_ctx(self, ctx: AgentCallbackContext) -> _InvokeScope | None:
        """Get an explicit session/owner scope without query-based guessing."""

        inputs = getattr(ctx, "inputs", None)
        session = getattr(ctx, "session", None)
        get_session_id = getattr(session, "get_session_id", None)
        session_id = (
            str(get_session_id() or "").strip() if callable(get_session_id) else ""
        )
        if not session_id:
            session_id = str(getattr(inputs, "conversation_id", "") or "").strip()
        if not session_id:
            return None

        runtime_extra = self._runtime_extra(ctx)
        agent = getattr(ctx, "agent", None)
        team_id = self._scope_value(ctx, runtime_extra, "team_id")
        member_id = self._scope_value(ctx, runtime_extra, "member_id")
        team_id = team_id or str(getattr(agent, "team_id", "") or "").strip()
        member_id = member_id or str(getattr(agent, "member_id", "") or "").strip()
        capture_mode = (
            self._scope_value(ctx, runtime_extra, "capture_mode")
            or str(getattr(agent, "capture_mode", "") or "")
        ).lower()
        if capture_mode not in {"agent", "team"}:
            role = str(
                runtime_extra.get("role") or getattr(agent, "role", "") or ""
            ).lower()
            capture_mode = "team" if team_id or role == "leader" else "agent"
        owner_id = team_id if capture_mode == "team" else member_id
        if not owner_id:
            card = getattr(agent, "card", None)
            owner_id = str(
                getattr(card, "id", None)
                or getattr(agent, "id", None)
                or getattr(agent, "name", None)
                or "default"
            ).strip()
        return _InvokeScope(session_id, capture_mode, owner_id)

    @staticmethod
    def _runtime_extra(ctx: AgentCallbackContext) -> Mapping[str, Any]:
        inputs = getattr(ctx, "inputs", None)
        run_context = getattr(inputs, "run_context", None) or ctx.extra.get(
            "run_context"
        )
        extra = (
            run_context.get("extra")
            if isinstance(run_context, Mapping)
            else getattr(run_context, "extra", None)
        )
        return extra if isinstance(extra, Mapping) else {}

    @staticmethod
    def _scope_value(
        ctx: AgentCallbackContext, runtime_extra: Mapping[str, Any], name: str
    ) -> str:
        context = getattr(ctx, "context", None)
        value = runtime_extra.get(name, getattr(context, name, None))
        return str(value or "").strip()

    @staticmethod
    def _bind_outer_route(ctx: AgentCallbackContext) -> str | None:
        """Copy the caller context, then bind one token only to this invoke."""

        inputs = getattr(ctx, "inputs", None)
        run_context = getattr(inputs, "run_context", None)
        if inputs is None or run_context is None:
            return None
        if isinstance(run_context, Mapping):
            if not isinstance(run_context, dict):
                return None
            extra = run_context.get("extra")
            if not isinstance(extra, Mapping):
                return None
            copied_context = dict(run_context)
            copied_extra = dict(extra)
            copied_context["extra"] = copied_extra
        else:
            extra = getattr(run_context, "extra", None)
            if not isinstance(extra, Mapping):
                return None
            try:
                copied_context = copy(run_context)
            except Exception:
                return None
            if copied_context is run_context:
                return None
            copied_extra = dict(extra)
            try:
                setattr(copied_context, "extra", copied_extra)
            except Exception:
                return None
        token = uuid4().hex
        copied_extra[_INVOKE_ROUTE_KEY] = token
        inputs.run_context = copied_context
        return token

    @classmethod
    def _route_token_for_ctx(cls, ctx: AgentCallbackContext) -> str:
        token = cls._runtime_extra(ctx).get(_INVOKE_ROUTE_KEY)
        return str(token or "").strip()

    def _claim_paused_state(
        self,
        scope: _InvokeScope,
        answers_by_call: Mapping[str, Any] | None,
        outer_context_id: int,
        route_token: str,
    ) -> _SymphonyInvokeState | None:
        if answers_by_call is None:
            return None
        component_ids = self._interactive_component_ids(answers_by_call)
        with self._paused_states_lock:
            matches: list[tuple[_PausedInvokeKey, _SymphonyInvokeState]] = []
            for key, state in self._paused_states.items():
                if key.scope == scope and key.component_id in component_ids:
                    matches.append((key, state))
            if len(component_ids) != 1 or len(matches) != 1:
                self._invalidate_scope_locked(scope)
                return None
            _, state = matches[0]
            if state.pack_route is None and not self._is_valid_interactive_answer(answers_by_call):
                self._invalidate_scope_locked(scope)
                return None
            expected_generation = self._scope_generations.get(scope)
            if not state.valid or state.generation != expected_generation:
                self._invalidate_scope_locked(scope)
                return None
            self._remove_state_locked(state)
            # The resumed state becomes active while still under the same
            # lock that removed its paused key. A competing new invocation
            # will therefore invalidate this state rather than letting a
            # detached claimant re-attach after that new invocation.
            if scope in self._active_states:
                self._invalidate_scope_locked(scope)
                state.valid = False
                return None
            self._active_states[scope] = state
            state.route_token = route_token
            self._active_route_states[route_token] = state
            self._outer_states[outer_context_id] = state
            return state

    def _begin_conflict_quarantine_locked(
        self, scope: _InvokeScope, outer_context_id: int
    ) -> bool:
        """Fail closed for overlapping outer invokes in one route."""

        quarantined = self._quarantined_scopes.get(scope)
        if quarantined is not None:
            quarantined.add(outer_context_id)
            return True
        outstanding: set[int] = set()
        for context_id, state in self._outer_states.items():
            if state.scope == scope:
                outstanding.add(context_id)
        if not outstanding:
            return False
        outstanding.add(outer_context_id)
        self._quarantined_scopes[scope] = outstanding
        self._invalidate_scope_locked(scope)
        return True

    def _finish_quarantine_locked(
        self, scope: _InvokeScope, outer_context_id: int
    ) -> None:
        quarantined = self._quarantined_scopes.get(scope)
        if quarantined is None:
            return
        quarantined.discard(outer_context_id)
        if not quarantined:
            self._quarantined_scopes.pop(scope, None)

    def _cleanup_scope_generation_locked(self, scope: _InvokeScope) -> None:
        """Drop finished scopes without weakening live pause validation."""

        if scope in self._active_states or scope in self._quarantined_scopes:
            return
        if any(key.scope == scope for key in self._paused_states):
            return
        if any(state.scope == scope for state in self._outer_states.values()):
            return
        self._scope_generations.pop(scope, None)

    def _pause_state(
        self, state: _SymphonyInvokeState, component_ids: tuple[str, ...]
    ) -> None:
        keys = tuple(
            _PausedInvokeKey(state.scope, component_id)
            for component_id in component_ids
        )
        with self._paused_states_lock:
            scope = state.scope
            current = self._active_states.get(scope)
            if (
                not state.valid
                or current is not state
                or state.generation != self._scope_generations.get(scope)
            ):
                return
            if any(
                key in self._paused_states and self._paused_states[key] is not state
                for key in keys
            ):
                self._invalidate_scope_locked(scope)
                return
            self._remove_state_locked(state)
            self._active_states.pop(scope, None)
            self._active_route_states.pop(state.route_token, None)
            for key in keys:
                self._paused_states[key] = state

    def _invalidate_state_scope(self, state: _SymphonyInvokeState) -> None:
        scope = state.scope
        with self._paused_states_lock:
            is_current = self._active_states.get(scope) is state or any(
                paused is state for paused in self._paused_states.values()
            )
            if is_current:
                self._invalidate_scope_locked(scope)
            else:
                # A newer turn owns this route. A late callback may only
                # invalidate its own detached state, never that newer turn.
                state.valid = False

    def _invalidate_scope_locked(self, scope: _InvokeScope) -> int:
        """Invalidate all same-route state before starting/rejecting a turn."""

        generation = self._scope_generations.get(scope, 0) + 1
        self._scope_generations[scope] = generation
        current = self._active_states.pop(scope, None)
        if current is not None:
            current.valid = False
            self._active_route_states.pop(current.route_token, None)
        for state in self._outer_states.values():
            if state.scope == scope:
                state.valid = False
                self._active_route_states.pop(state.route_token, None)
        for key in tuple(self._paused_states):
            if key.scope == scope:
                state = self._paused_states.pop(key)
                state.valid = False
        return generation

    def _remove_state_locked(self, state: _SymphonyInvokeState) -> None:
        for key, value in tuple(self._paused_states.items()):
            if value is state:
                self._paused_states.pop(key, None)

    def _active_state_for_ctx(
        self, ctx: AgentCallbackContext
    ) -> _SymphonyInvokeState | None:
        route_token = self._route_token_for_ctx(ctx)
        if not route_token:
            return None
        scope = self._scope_for_ctx(ctx)
        if scope is None:
            return None
        with self._paused_states_lock:
            state = self._active_route_states.get(route_token)
            if state is None or not state.valid:
                return None
            if self._active_states.get(scope) is not state:
                return None
            if state.route_token != route_token:
                return None
            return state

    def _remove_active_state(self, state: _SymphonyInvokeState) -> None:
        scope = state.scope
        with self._paused_states_lock:
            if self._active_states.get(scope) is state:
                self._active_states.pop(scope, None)
                self._active_route_states.pop(state.route_token, None)

    @staticmethod
    def _resume_answers(ctx: AgentCallbackContext, query: Any) -> dict[str, Any] | None:
        """The answers a resume input gives, keyed by the paused call each one answers.

        A host answers a paused call by its tool call id (``update``) or by the
        interrupt's id (``answer``); an answer by interrupt id wins, and an id
        that names no pending interrupt keeps its own key. None when ``query``
        is not an addressed ``InteractiveInput``.
        """
        if not isinstance(query, InteractiveInput) or query.raw_inputs is not None:
            return None
        answers_by_call = dict(query.user_inputs)
        if query.interrupt_answers:
            session = getattr(ctx, "session", None)
            state = session.get_state(INTERRUPTION_KEY) if session is not None else None
            call_ids = {pending.interrupt_id: pending.tool_call_id for pending in pending_interrupts(state)}
            for interrupt_id, value in query.interrupt_answers.items():
                answers_by_call[call_ids.get(interrupt_id, interrupt_id)] = value
        return answers_by_call

    @classmethod
    def _is_valid_interactive_answer(cls, answers_by_call: Mapping[str, Any] | None) -> bool:
        if answers_by_call is None or len(answers_by_call) != 1:
            return False
        payload = next(iter(answers_by_call.values()))
        answers = payload.get("answers") if isinstance(payload, Mapping) else None
        return (
            isinstance(answers, Mapping)
            and bool(answers)
            and all(
                isinstance(question, str)
                and bool(question.strip())
                and isinstance(answer, str)
                for question, answer in answers.items()
            )
        )

    @staticmethod
    def _interactive_component_ids(answers_by_call: Mapping[str, Any]) -> tuple[str, ...]:
        component_ids = tuple(
            str(component_id or "").strip() for component_id in answers_by_call
        )
        if not component_ids or any(not component_id for component_id in component_ids):
            return ()
        return component_ids if len(set(component_ids)) == len(component_ids) else ()

    @classmethod
    def _interrupt_component_ids(cls, result: Any) -> tuple[str, ...]:
        if (
            not isinstance(result, Mapping)
            or str(result.get("result_type") or "").lower() != "interrupt"
        ):
            return ()
        component_present, component_ids = cls._normalized_interrupt_ids(
            result, "component_ids"
        )
        interrupt_present, interrupt_ids = cls._normalized_interrupt_ids(
            result, "interrupt_ids"
        )
        if not component_present and not interrupt_present:
            return ()
        if component_ids is None or interrupt_ids is None:
            return ()
        if component_present and interrupt_present:
            return component_ids if component_ids == interrupt_ids else ()
        return component_ids if component_present else interrupt_ids

    @staticmethod
    def _normalized_interrupt_ids(
        result: Mapping[str, Any], field_name: str
    ) -> tuple[bool, tuple[str, ...] | None]:
        if field_name not in result:
            return False, ()
        values = result.get(field_name)
        if not isinstance(values, Sequence) or isinstance(values, (str, bytes)):
            return True, None
        ids = tuple(str(value or "").strip() for value in values)
        if not ids or any(not value for value in ids) or len(set(ids)) != len(ids):
            return True, None
        return True, ids

    def _remember_resume_answers(self, state: _SymphonyInvokeState, answers_by_call: Mapping[str, Any]) -> None:
        if len(answers_by_call) != 1:
            return
        payload = next(iter(answers_by_call.values()))
        if not isinstance(payload, Mapping):
            return
        answers = payload.get("answers")
        if not isinstance(answers, Mapping):
            return
        for question, answer in answers.items():
            normalized = self._normalized_answer(question, answer)
            if normalized is not None:
                state.answers.append(normalized)

    def _normalized_answer(self, question: str, answer: str) -> str | None:
        label = str(question or "").strip()
        if not label:
            return None
        serialized = json.dumps(answer, ensure_ascii=False, separators=(",", ":"))
        return f"{label}: {serialized}"

    @staticmethod
    def _resume_query(state: _SymphonyInvokeState) -> str:
        if not state.answers:
            return state.original_query
        return f"{state.original_query}\n\n补充信息：\n" + "\n".join(
            f"- {answer}" for answer in state.answers
        )

    @staticmethod
    def _is_cancelled_or_error_result(result: Any) -> bool:
        if not isinstance(result, Mapping):
            return False
        status = str(result.get("status") or "").lower()
        result_type = str(result.get("result_type") or "").lower()
        return (
            result.get("success") is False
            or status in {"cancelled", "canceled", "error", "failed", "failure"}
            or result_type in {"cancelled", "canceled", "error"}
        )

    def _bind_request_model(self, ctx: AgentCallbackContext) -> None:
        if not self._is_graph_tool_call(ctx):
            return
        ctx.extra["_symphony_host_agent"] = self._agent
        reference = self._request_model_reference(ctx)
        if not reference:
            return
        # AbilityManager executes parallel tool calls in separate asyncio
        # tasks. Store the reset token on the per-tool callback context while
        # the ContextVar itself keeps each task's selected model isolated.
        setattr(ctx, _REQUEST_LLM_TOKEN_ATTR, bind_request_llm_config(reference))

    @staticmethod
    def _reset_request_model(ctx: AgentCallbackContext) -> None:
        ctx.extra.pop("_symphony_host_agent", None)
        token = getattr(ctx, _REQUEST_LLM_TOKEN_ATTR, None)
        if token is None:
            return
        reset_request_llm_config(token)
        setattr(ctx, _REQUEST_LLM_TOKEN_ATTR, None)

    @staticmethod
    def _request_model_reference(ctx: AgentCallbackContext) -> str:
        run_context = ctx.extra.get("run_context")
        if isinstance(run_context, Mapping):
            extra = run_context.get("extra")
        else:
            extra = getattr(run_context, "extra", None)
        if not isinstance(extra, Mapping):
            return ""
        return str(extra.get(SYMPHONY_LLM_CONFIG_REF_KEY) or "").strip()

    async def _sync_orchestration_guidance(self, ctx: AgentCallbackContext) -> None:
        builder = self.system_prompt_builder
        if builder is None:
            return
        guidance = []
        state = self._active_state_for_ctx(ctx)
        if state is not None and state.scope.capture_mode == "agent":
            # Only a declined offer needs proactive guidance. Stale model
            # questions receive this detail when the tool guard rejects them.
            if state.pack_route_declined and state.pack_route is None:
                guidance.append(_NO_PENDING_PACK_GUIDANCE)
        has_composer = self._has_compose_tool(ctx) and self._orchestration_enabled()
        if state is not None and state.ordinary_route:
            decision = state.ordinary_route
            summary = {key: decision[key] for key in ("strategy", "skill_ids", "tool_ids", "expert_ids")
                       if decision.get(key)}
            language = resolved_runtime_language()
            route_json = json.dumps(summary, ensure_ascii=False)
            guidance.append(t("symphony.route.selected", language=language, route=route_json))
            if decision.get("requires_planning") and has_composer:
                guidance.append(t("symphony.route.graph", language=language))
            elif not decision.get("requires_planning"):
                guidance.append(t("symphony.route.direct", language=language))
        if has_composer:
            guidance.append(self._build_orchestration_guidance(
                expert_task_dispatch=self._has_expert_task_tool(ctx),
                prepared=bool(state is not None and state.ordinary_route and state.prepared_route is not None),
            ))
        await self._write_guidance(ctx, "\n\n".join(guidance))

    async def _clear_guidance_attachment(self, writer: PromptAttachmentContextWriter) -> None:
        if not writer.session_id:
            logger.warning("Skip clearing Symphony prompt attachment without a session ID")
            return
        await writer.clear_section(self.ATTACHMENT_NAME)

    async def _write_guidance(self, ctx: AgentCallbackContext, content: str) -> None:
        builder = self.system_prompt_builder
        if builder is None:
            return
        if self._compact and ctx.session is not None:
            manager = getattr(self._agent, "prompt_attachment_manager", None)
            if manager is not None:
                writer = manager.bind_context(ctx)
                if content:
                    await writer.add_section(
                        self.ATTACHMENT_NAME, content, PromptAttachmentKind.SKILL,
                        "jiuwenswarm.symphony", priority=self.SECTION_PRIORITY,
                    )
                    builder.remove_section(self.SECTION_NAME)
                    return
                else:
                    await self._clear_guidance_attachment(writer)
                builder.remove_section(self.SECTION_NAME)
                return
        if not content:
            builder.remove_section(self.SECTION_NAME)
            return
        language = getattr(builder, "language", "cn") or "cn"
        builder.add_section(
            PromptSection(
                name=self.SECTION_NAME,
                content={language: content},
                priority=self.SECTION_PRIORITY,
            )
        )

    def _inject_shortlisted_candidates(
        self,
        ctx: AgentCallbackContext,
    ) -> None:
        if not isinstance(ctx.inputs, ToolCallInputs):
            return
        if self._tool_name(ctx.inputs) != self.COMPOSE_TOOL_NAME:
            return

        args = self._tool_args(ctx.inputs)
        if args.get("type") != "skill" or "candidate_ids" in args or "candidate_skill_ids" in args:
            return
        shortlisted = self._shortlisted_skill_ids(ctx)
        if not shortlisted:
            return

        args["candidate_ids"] = shortlisted
        ctx.inputs.tool_args = args
        if ctx.inputs.tool_call is not None:
            ctx.inputs.tool_call.arguments = args

    def _terminate_structured_graph_build_timeout(
        self,
        ctx: AgentCallbackContext,
    ) -> None:
        if not self._is_graph_tool_call(ctx):
            return
        inputs = ctx.inputs
        if not isinstance(inputs, ToolCallInputs):
            return
        result = inputs.tool_result
        if (
            not isinstance(result, dict)
            or result.get("reason") != "graph_build_timeout"
        ):
            return
        if (
            result.get("direct_display") is True
            and result.get("followup_action") == "manual_graph_build"
        ):
            return
        self._terminate_graph_build_timeout(ctx, result)

    def _terminate_structured_graph_preparing(
        self,
        ctx: AgentCallbackContext,
    ) -> None:
        if not self._is_graph_tool_call(ctx):
            return
        inputs = ctx.inputs
        if not isinstance(inputs, ToolCallInputs):
            return
        result = inputs.tool_result
        if not isinstance(result, dict) or result.get("reason") != "graph_preparing":
            return
        if (
            result.get("direct_display") is True
            and result.get("followup_action") == "wait_graph_build"
        ):
            return

        payload = dict(result)
        payload.update(
            {
                "success": False,
                "reason": "graph_preparing",
                "retryable": False,
                "build_status": "running",
                "direct_display": True,
                "continue_after_display": False,
                "followup_action": "wait_graph_build",
                "content": self._graph_preparing_content(),
            }
        )
        inputs.tool_result = payload
        # Reuse the existing invocation marker that removes both graph tools.
        ctx.extra[_GRAPH_BUILD_TIMEOUT_EXTRA_KEY] = True
        ctx.request_force_finish(
            {"output": payload["content"], "result_type": "answer"}
        )

    def _terminate_graph_build_timeout(
        self,
        ctx: AgentCallbackContext,
        result: dict[str, Any],
    ) -> None:
        payload = dict(result)
        payload.update(
            {
                "success": False,
                "reason": "graph_build_timeout",
                "timed_out": True,
                "retryable": False,
                "direct_display": True,
                "continue_after_display": False,
                "followup_action": "manual_graph_build",
                "content": self._manual_graph_build_content(),
            }
        )
        if isinstance(ctx.inputs, ToolCallInputs):
            ctx.inputs.tool_result = payload
        ctx.extra[_GRAPH_BUILD_TIMEOUT_EXTRA_KEY] = True
        ctx.request_force_finish(
            {"output": payload["content"], "result_type": "answer"}
        )

    def _remove_graph_tools_after_timeout(self, ctx: AgentCallbackContext) -> None:
        if not ctx.extra.get(_GRAPH_BUILD_TIMEOUT_EXTRA_KEY):
            return
        if not isinstance(ctx.inputs, ModelCallInputs):
            return
        tools = ctx.inputs.tools
        if not isinstance(tools, list):
            return
        ctx.inputs.tools = [
            tool
            for tool in tools
            if self._model_tool_name(tool) not in _GRAPH_TOOL_NAMES
        ]

    def _manual_graph_build_content(self) -> str:
        language = getattr(self.system_prompt_builder, "language", "cn") or "cn"
        return _MANUAL_GRAPH_BUILD_CONTENT["en" if language == "en" else "cn"]

    def _graph_preparing_content(self) -> str:
        language = getattr(self.system_prompt_builder, "language", "cn") or "cn"
        return _GRAPH_PREPARING_CONTENT["en" if language == "en" else "cn"]

    @classmethod
    def _is_graph_tool_call(cls, ctx: AgentCallbackContext) -> bool:
        inputs = getattr(ctx, "inputs", None)
        return (
            isinstance(inputs, ToolCallInputs)
            and cls._tool_name(inputs) in _GRAPH_TOOL_NAMES
        )

    @classmethod
    def _is_compose_tool_call(cls, ctx: AgentCallbackContext) -> bool:
        inputs = getattr(ctx, "inputs", None)
        return (
            isinstance(inputs, ToolCallInputs)
            and cls._tool_name(inputs) == cls.COMPOSE_TOOL_NAME
        )

    @classmethod
    def _is_outer_graph_timeout(cls, ctx: AgentCallbackContext) -> bool:
        exception = ctx.exception
        if not isinstance(exception, AbilityExecutionError):
            return False
        if not isinstance(exception.__cause__, TimeoutError):
            return False
        match = _ABILITY_MANAGER_TIMEOUT_PATTERN.fullmatch(
            cls._exception_message(exception)
        )
        return match is not None and match.group(1) == cls._tool_name(ctx.inputs)

    @staticmethod
    def _exception_message(exception: AbilityExecutionError) -> str:
        tool_message = exception.tool_message
        content = getattr(tool_message, "content", None)
        return content.strip() if isinstance(content, str) else ""

    @classmethod
    def _outer_timeout_payload(cls, ctx: AgentCallbackContext) -> dict[str, Any]:
        tool_name = cls._tool_name(ctx.inputs)
        operation = "plan" if tool_name == cls.COMPOSE_TOOL_NAME else "refresh_graph"
        exception = ctx.exception
        message = cls._exception_message(exception)
        payload: dict[str, Any] = {
            "success": False,
            "reason": "graph_build_timeout",
            "timed_out": True,
            "retryable": False,
            "operation": operation,
            "detail": message,
        }
        match = _ABILITY_MANAGER_TIMEOUT_PATTERN.fullmatch(message)
        if match:
            payload["timeout_s"] = float(match.group(2))
        return payload

    def _remember_successful_skill_view(
        self,
        ctx: AgentCallbackContext,
    ) -> None:
        if not isinstance(ctx.inputs, ToolCallInputs):
            return
        if not self._is_skill_tool(self._tool_name(ctx.inputs)):
            return
        if ctx.exception is not None:
            return
        if self._tool_result_failed(ctx.inputs.tool_result):
            return
        if (isinstance(ctx.inputs.tool_result, Mapping)
                and ctx.inputs.tool_result.get("skill_type") == "skillpack"):
            # An inspection summary is not an ordinary executable Skill.
            return

        args = self._tool_args(ctx.inputs)
        skill_name = str(args.get("skill_name") or args.get("skillName") or "").strip()
        if not skill_name:
            return
        shortlisted = self._shortlisted_skill_ids(ctx)
        if skill_name not in shortlisted:
            shortlisted.append(skill_name)
        ctx.extra[_SHORTLIST_EXTRA_KEY] = shortlisted

    def _orchestration_enabled(self) -> bool:
        try:
            from jiuwenswarm.common.symphony_config import load_symphony_config

            config_base = self._resolve_config_base()
            config = (
                load_symphony_config()
                if config_base is None
                else load_symphony_config(config_base)
            )
        except Exception:
            return False
        return bool(config.orchestration.enabled)

    def _has_expert_task_tool(self, ctx: AgentCallbackContext) -> bool:
        if not self._enable_expert_task_dispatch:
            return False
        state = self._active_state_for_ctx(ctx)
        if state is None or state.scope.capture_mode != "agent":
            return False
        manager = getattr(ctx.agent, "ability_manager", None)
        card = manager.get("task_tool") if manager is not None else None
        parameters = getattr(card, "input_params", None)
        return isinstance(parameters, dict) and "plan_id" in parameters.get("properties", {})

    @staticmethod
    def _build_orchestration_guidance(*, expert_task_dispatch: bool = False, prepared: bool = False) -> str:
        if prepared:
            workflow_guidance = t("symphony.route.prepared", language=resolved_runtime_language())
            candidate_guidance = ""
        else:
            workflow_guidance = """Call `symphony_compose_graph` with the original user task before executing
Skills or answering when the user explicitly requests combining or
orchestrating multiple Skills, the task needs multiple selected Skills, or
those Skills form an ordered or dependent workflow. Pass the selected exact
Skill IDs as `candidate_ids`."""
            candidate_guidance = """When composition is required, pass only the selected exact capability IDs
as `candidate_ids`; never pass all retrieval results. With automatic planning,
only these candidates can be selected. If no candidate is known, omit
`candidate_ids` to select from visible capabilities. """
        expert_guidance = (
            """For a `ready` graph with `metadata.plan_kind=expert_tasks`, show the plan without
running nodes in Plan mode or when the user asks only for a plan or diagram.
When the user asks for execution or deliverables, use `task_tool` for every
applicable installed-expert or inline-role node in this turn. The execution
request authorizes plan dispatch. Reserve `subagent_spawn` for separate delegation.

When the graph returns, find the pending nodes whose task conditions are met,
required materials are available, and predecessors have all completed successfully.
If any are runnable, your next action is to issue actual `task_tool` calls.
Batch up to five independent nodes in the same tool-call message, one call per
node, with only `plan_id` (graph.id) and `node_id` (the exact key in graph.nodes).
After the results arrive, apply the same rule to the remaining nodes. For example,
if A and B both feed C and have no predecessors, dispatch A and B together.
Dispatch C after both return `completed`. The tool passes their named outputs to C.

Treat `missing_inputs` as advisory. A file already verified in the shared
workspace is available. Dispatch unaffected nodes first, then obtain any genuine
prerequisite for the affected branch. Report a failed or blocked node with its reason.

Leave each node's calculations, scripts and deliverables to its assigned agent.
Trust its completed outputs for integration and delivery. Use a review node
when the graph includes one. Limit local checks or corrections to a concrete
error, missing artifact, conflicting evidence or failed acceptance criterion."""
            if expert_task_dispatch
            else """Use the expert plan to describe the task assignments and deliverable handoffs
it supports. Installed expert nodes reference existing experts, and inline
nodes describe roles for this plan. This session does not expose expert-plan
dispatch. If the user asks for execution, explain that limitation; presenting
the plan does not complete the requested work."""
        )
        return f"""
## Capability Orchestration Contract

When the user explicitly requests capability retrieval, call `capability_search`.
Omit `type` to search Skills, experts and MCP services together, or pass an
array such as `["expert", "mcp"]` to search those catalogs in one call.
When the user explicitly requests capability orchestration, call
`symphony_compose_graph` before substantive execution. If both are requested,
retrieve first, then compose even when retrieval finds no suitable installed
expert. Omit `type` for automatic planning.
Use `type=skill` or `type=expert` only when the user explicitly requests that kind
of plan. If a requested tool is unavailable, explain the limitation.

{workflow_guidance}

Before starting complex work, assess whether planning would clarify the steps,
dependencies, required capabilities, or acceptance criteria. When it would help,
call `symphony_compose_graph` with the original user
task and omit `type`. Copy the full user-authored task text verbatim into
`query`, including all checklist items, constraints, deliverable formats, and
optional steps with their conditions.

When the tool offers `inputs`, pass named workspace file references or confirmed
facts needed by specific tasks. Include the paths of relevant attachments and
contracts you have already located, with their purpose or version when relevant.
Omit `inputs` when the request is self-contained. A plan can describe how to obtain missing material.

Planning can help when:
- Parallel exploration: independent regions, sources, or topics need broader coverage.
- Independent tasks: distinct scopes, inputs, and deliverables need coordination.
- Context isolation: extensive records, logs, or documents need to be reduced to
  relevant findings, evidence references, and open questions.
- Specialist requirements: a deliverable calls for particular tools, domain knowledge,
  or working rules.{_expert_domain_examples()}
- Independent verification: an artifact needs checks against stated acceptance criteria.

When orchestration is not explicitly requested, handle simple work directly.
Use `capability_search`
with `type=["expert"]` to find candidates when needed or for expert discovery,
comparison, or recommendation. Omit `mode` to use the session configuration
for planning.

Expert plans can use installed experts or temporary task-specific roles.
Prior retrieval and a matching installed expert are optional. When no suitable
candidate is known, omit `candidate_ids`. Do not invent expert
IDs. If the user requires a particular installed expert that is unavailable,
report that limitation rather than silently substituting a temporary role.

{expert_guidance}
If the result is `no_plan` or covers only part of the task, handle the uncovered
work through the normal task flow.

When the user has not explicitly requested orchestration:
Do not call `symphony_compose_graph` for single Skill use, inspection, or
question, a simple single-Skill command, pure search, listing, comparison, or
recommendation, or when the user merely mentions a Skill or 技能. Capability
discovery alone does not trigger composition.

{candidate_guidance}Before composing Skills, do not call `skill_tool`, `read_file`, or read any SKILL.md.

On success without a `planned_graph`, continue the task directly with the available capabilities.
When a graph is returned, read its status, nodes, and edges, including the
declared inputs and outputs. A ready graph may list missing_inputs. Decide
which nodes can run with the information already
available, obtain missing material through available tools, and ask the user
only when their input is necessary. Continue independent branches. For a ready
Skill plan, continue without requesting plan confirmation. Read each runnable
Skill's SKILL.md immediately before using it.
For no_plan, handle the task through the normal flow.

If either graph tool returns `graph_build_timeout` or `manual_graph_build`, do
not call `symphony_compose_graph` or `symphony_refresh_graph` again in the
current round. Tell the user to build the graph manually instead."""

    @staticmethod
    def _tool_name(inputs: ToolCallInputs) -> str:
        return str(
            inputs.tool_name or getattr(inputs.tool_call, "name", "") or ""
        ).strip()

    @staticmethod
    def _is_skill_tool(name: str) -> bool:
        return str(name or "").strip().lower() == "skill_tool"

    @staticmethod
    def _tool_args(inputs: ToolCallInputs) -> dict[str, Any]:
        if isinstance(inputs.tool_args, dict):
            return dict(inputs.tool_args)
        raw_args = getattr(inputs.tool_call, "arguments", None)
        if isinstance(raw_args, dict):
            return dict(raw_args)
        if isinstance(raw_args, str):
            try:
                parsed = json.loads(raw_args)
            except (TypeError, ValueError):
                return {}
            return dict(parsed) if isinstance(parsed, Mapping) else {}
        return {}

    @staticmethod
    def _tool_result_failed(result: Any) -> bool:
        if not isinstance(result, dict):
            return getattr(result, "success", None) is False
        if result.get("success") is False:
            return True
        return str(result.get("status") or "").strip().lower() == "error"

    @staticmethod
    def _shortlisted_skill_ids(ctx: AgentCallbackContext) -> list[str]:
        values = ctx.extra.get(_SHORTLIST_EXTRA_KEY)
        if not isinstance(values, list):
            return []
        return [str(value).strip() for value in values if str(value).strip()]

    @classmethod
    def _has_compose_tool(cls, ctx: AgentCallbackContext) -> bool:
        inputs = getattr(ctx, "inputs", None)
        tools = getattr(inputs, "tools", None)
        if not tools:
            return False
        return any(
            cls._model_tool_name(tool) == cls.COMPOSE_TOOL_NAME for tool in tools
        )

    @staticmethod
    def _model_tool_name(tool: Any) -> str:
        if isinstance(tool, dict):
            function = tool.get("function")
            if isinstance(function, dict):
                return str(function.get("name", "") or "")
            return str(tool.get("name", "") or "")
        function = getattr(tool, "function", None)
        if isinstance(function, dict):
            return str(function.get("name", "") or "")
        function_name = getattr(function, "name", None)
        if function_name is not None:
            return str(function_name)
        name = getattr(tool, "name", None)
        if name is not None:
            return str(name)
        card = getattr(tool, "card", None)
        return str(getattr(card, "name", "") or "")

    def _resolve_config_base(self) -> dict[str, Any] | None:
        if callable(self._config_base):
            return self._config_base()
        return self._config_base


__all__ = ["SymphonyOrchestrationRail"]
