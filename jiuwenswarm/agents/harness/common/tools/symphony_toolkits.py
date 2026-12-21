"""Agent-facing Symphony tools."""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Mapping
from contextvars import ContextVar
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable

from openjiuwen.core.foundation.tool import LocalFunction, Tool, ToolCard, ToolExposure

from jiuwenswarm.agents.harness.common.tool_progress_context import (
    current_tool_progress,
)
from jiuwenswarm.common.i18n import t
from jiuwenswarm.common.symphony_config import load_symphony_config
from jiuwenswarm.enterprise.config.preferred_language import resolve_preferred_language
from jiuwenswarm.runtime.symphony.adapter import normalize_candidate_ids
from jiuwenswarm.runtime.symphony.planning_inputs import (
    DISPATCH_GRAPH_ATTR,
    PLANNING_INPUTS_ATTR,
    PLANNING_INPUTS_SCHEMA,
    annotate_unavailable_inputs,
    prepare_planning_inputs,
    supports_planning_inputs,
)
if TYPE_CHECKING:
    from jiuwenswarm.runtime.symphony.service import SwarmSymphonyService
from jiuwenswarm.runtime.symphony.llm import LLMConfig, current_request_llm_config, resolve_request_llm_config

logger = logging.getLogger(__name__)

_DEFAULT_SERVICE_TIMEOUT_S = 1800.0
_COMPOSE_SERVICE_TIMEOUT_S = 3300.0
_COMPOSE_CALLBACK_CONTEXT: ContextVar[Any] = ContextVar("symphony_compose_callback", default=None)
EXPERIENCE_ROUTE_TIMEOUT_S = 60.0
PREPARED_ROUTE_ATTR = "_symphony_prepared_route"
ROUTE_REQUEST_ID_ATTR = "_symphony_route_request_id"


def get_swarm_symphony_service() -> SwarmSymphonyService:
    """Resolve the optional service only when a real Symphony tool uses it."""
    from jiuwenswarm.runtime.symphony.service import get_swarm_symphony_service as get_service
    return get_service()


def _ordinary_skills(skills: dict[str, Any]) -> tuple[list[dict[str, str]], set[str]]:
    """Check the same live session roots that skill_tool uses, including external directories."""
    from jiuwenswarm.server.runtime.skill.skillpack import SkillPackValidationError, read_skill_kind

    visible = []
    packs = set()
    for name, skill in skills.items():
        directory = getattr(skill, "directory", None)
        kind = getattr(skill, "skill_type", "")
        if directory:
            try:
                kind = read_skill_kind(Path(directory), strict=True)
            except SkillPackValidationError:
                # A stale session entry cannot establish an executable ordinary Skill.
                continue
        if kind == "skillpack":
            packs.add(name)
            continue
        visible.append({"id": name, "name": name, "description": skill.description or ""})
    return visible, packs


async def prepare_experience_route(
    ctx: Any, *, agent: Any, query: str, experiences: list[dict[str, Any]],
    request_id: str, model_reference: str, reconsiderations: int = 0,
    model_provider: Callable[[], Any] | None = None,
) -> dict[str, Any]:
    """Classify once before the first model turn without preparing a graph or executing a Pack."""
    try:
        async with asyncio.timeout(EXPERIENCE_ROUTE_TIMEOUT_S):
            context = await SymphonyToolkit.planning_context(ctx, agent=agent, request_id=request_id)
            if not context or not request_id:
                return {"success": False, "reason": "routing_context_unavailable"}
            visible = {item["id"] for item in context["skills"]}
            candidates = [item for item in experiences if set(item["members"]).issubset(visible)]
            if not candidates and not reconsiderations:
                return {"success": False, "reason": "no_visible_experience"}
            context.update(experiences=candidates, reconsiderations=reconsiderations)
            if model_reference:
                config = resolve_request_llm_config(model_reference)
            elif model_provider is not None:
                config = LLMConfig.from_model(model_provider())
            else:
                config = current_request_llm_config()
            return await get_swarm_symphony_service().plan(
                query, capability_type="auto", context=context, llm_config=config, defer_planning=True,
            )
    except Exception as exc:
        logger.warning("Symphony experience routing unavailable (%s)", type(exc).__name__)
        return {"success": False, "reason": "experience_routing_unavailable", "detail": type(exc).__name__}


def _coerce_compose_inputs(inputs: Any) -> Any:
    if not isinstance(inputs, dict):
        return inputs
    normalized_inputs = dict(inputs)
    for key in ("candidate_ids", "candidate_skill_ids", "inputs"):
        value = inputs.get(key)
        if not isinstance(value, str):
            continue
        try:
            decoded = json.loads(value)
        except json.JSONDecodeError:
            continue
        if isinstance(decoded, list):
            normalized_inputs[key] = decoded
    return normalized_inputs


class _ComposeGraphLocalFunction(LocalFunction):
    accepts_tool_callback_context = True

    def __init__(self, card: ToolCard, func: Callable, *, team_mode: bool) -> None:
        super().__init__(card=card, func=func)
        self._team_mode = team_mode

    async def invoke(self, inputs: Any, **kwargs: Any) -> Any:
        if self._team_mode and isinstance(inputs, dict) and inputs.get("type") == "expert":
            return {
                "success": False,
                "reason": "team_expert_planning_unsupported",
                "retryable": False,
                "detail": t("tools.symphony.team_expert_planning_unsupported", language=resolve_preferred_language()),
            }
        args = _coerce_compose_inputs(inputs)
        if not isinstance(args, dict):
            return await super().invoke(args, **kwargs)
        available, unavailable = [], []
        if "inputs" in args:
            if not supports_planning_inputs():
                return {"success": False, "reason": "planning_inputs_unsupported", "detail": (
                    "Named planning inputs are unavailable in this environment."
                )}
            try:
                available, unavailable = await asyncio.to_thread(prepare_planning_inputs, args["inputs"])
            except ValueError as exc:
                return {"success": False, "reason": "invalid_planning_inputs", "detail": str(exc)}
            args["inputs"] = available
        context = kwargs.get("_tool_callback_context")
        if context is not None:
            setattr(context, PLANNING_INPUTS_ATTR, tuple(available))
        token = _COMPOSE_CALLBACK_CONTEXT.set(context)
        try:
            result = await super().invoke(args, **kwargs)
        finally:
            _COMPOSE_CALLBACK_CONTEXT.reset(token)
        return annotate_unavailable_inputs(result, unavailable)


class SymphonyToolkit:
    """Expose the process-local Symphony service as model-callable tools."""

    def __init__(
        self,
        service: SwarmSymphonyService | None = None,
        llm_config_provider: Callable[[], LLMConfig | None] | None = None,
    ) -> None:
        self._service = service
        self._llm_config_provider = llm_config_provider or current_request_llm_config

    @staticmethod
    def _resolve_timeout_s(default_s: float = 1800.0) -> float:
        return default_s

    async def _call_service(
        self,
        operation: str,
        *args: Any,
        **kwargs: Any,
    ) -> dict[str, Any]:
        logger.info(
            "[SymphonyToolkit] calling service: operation=%s",
            operation,
        )
        default_timeout_s = (
            _COMPOSE_SERVICE_TIMEOUT_S
            if operation == "plan"
            else _DEFAULT_SERVICE_TIMEOUT_S
        )
        timeout_s = self._resolve_timeout_s(default_timeout_s)

        def timeout_payload() -> dict[str, Any]:
            if operation not in {"plan", "refresh_graph"}:
                return {
                    "success": False,
                    "detail": f"symphony.{operation}: timeout after {timeout_s}s",
                }
            return {
                "success": False,
                "reason": "graph_build_timeout",
                "timed_out": True,
                "retryable": False,
                "operation": operation,
                "timeout_s": timeout_s,
                "detail": f"symphony.{operation}: timeout after {timeout_s}s",
            }

        timeout_context = None
        try:
            service = self._service or get_swarm_symphony_service()
            handler = getattr(service, operation)
            async with asyncio.timeout(timeout_s) as timeout_context:
                payload = await handler(*args, **kwargs)
        except asyncio.TimeoutError as exc:
            if timeout_context is not None and timeout_context.expired():
                return timeout_payload()
            logger.exception("Symphony service failed: %s", operation)
            return {"success": False, "detail": f"symphony.{operation}: {exc}"}
        except Exception as exc:  # noqa: BLE001
            logger.exception("Symphony service failed: %s", operation)
            return {"success": False, "detail": f"symphony.{operation}: {exc}"}

        if timeout_context is not None and timeout_context.expired():
            return timeout_payload()

        return (
            payload
            if isinstance(payload, dict)
            else {"success": True, "result": payload}
        )

    @staticmethod
    def _disabled_payload(method: str) -> dict[str, Any]:
        return {
            "success": False,
            "disabled": True,
            "method": method,
            "detail": "Symphony is disabled by config: symphony.orchestration.enabled=false",
        }

    def _llm_config_kwargs(
        self,
        operation: str,
    ) -> tuple[dict[str, Any], dict[str, Any] | None]:
        try:
            llm_config = self._llm_config_provider()
        except Exception as exc:  # noqa: BLE001 - tool boundary returns a payload
            logger.exception(
                "Symphony request model resolution failed: %s",
                operation,
            )
            return {}, {
                "success": False,
                "reason": "llm_config_unavailable",
                "retryable": False,
                "operation": operation,
                "detail": (
                    f"symphony.{operation}: request-selected model configuration "
                    f"is unavailable ({type(exc).__name__})"
                ),
            }
        return ({"llm_config": llm_config} if llm_config is not None else {}), None

    async def graph_status(self) -> dict[str, Any]:
        if not self.is_enabled():
            return self._disabled_payload("symphony_read_graph")
        return await self._call_service("graph_status")

    async def refresh_graph(self) -> dict[str, Any]:
        if not self.is_enabled():
            return self._disabled_payload("symphony_refresh_graph")
        kwargs: dict[str, Any] = {"progress": current_tool_progress()}
        return await self._call_service(
            "refresh_graph",
            **kwargs,
        )

    @classmethod
    def _compact_plan_payload(cls, payload: dict[str, Any]) -> dict[str, Any]:
        compact: dict[str, Any] = {
            "success": payload.get("success", True),
        }
        if bool(compact["success"]):
            planned_graph = payload.get("planned_graph")
            route = payload.get("execution_route")
            if not isinstance(planned_graph, dict) and not (
                isinstance(route, dict) and route.get("requires_planning") is False
            ):
                return {
                    "success": False,
                    "detail": "Symphony orchestration returned no planned_graph",
                }
            if isinstance(planned_graph, dict):
                compact["planned_graph"] = cls._public_planned_graph(planned_graph)
            graph_build = payload.get("graph_build")
            if isinstance(graph_build, dict) and graph_build.get("rebuilt") is True:
                compact["graph_build"] = cls._compact_graph_build(graph_build)
            return compact

        for key in (
            "disabled",
            "method",
            "reason",
            "detail",
            "error",
            "timed_out",
            "retryable",
            "build_status",
            "operation",
            "timeout_s",
        ):
            value = payload.get(key)
            if value not in (None, ""):
                compact[key] = value
        graph_status = payload.get("graph_status")
        if isinstance(graph_status, dict):
            compact["graph_status"] = cls._compact_graph_status(graph_status)
        graph_build = payload.get("graph_build")
        if isinstance(graph_build, dict):
            compact["graph_build"] = cls._compact_graph_build(graph_build)

        return compact

    @staticmethod
    def _public_planned_graph(planned_graph: dict[str, Any]) -> dict[str, Any]:
        """Omit node material bindings from the graph returned to the model."""
        graph = planned_graph.get("graph")
        nodes = graph.get("nodes") if isinstance(graph, dict) else None
        if not isinstance(nodes, dict):
            return planned_graph
        public_nodes = nodes.copy()
        for node_id, node in nodes.items():
            metadata = node.get("metadata") if isinstance(node, dict) else None
            if isinstance(metadata, dict) and "external_inputs" in metadata:
                public_metadata = metadata.copy()
                del public_metadata["external_inputs"]
                public_nodes[node_id] = {**node, "metadata": public_metadata}
        return {**planned_graph, "graph": {**graph, "nodes": public_nodes}}

    @staticmethod
    def _compact_graph_status(status: dict[str, Any]) -> dict[str, Any]:
        compact = _copy_compact_fields(
            status,
            (
                "success",
                "exists",
                "stale",
                "skill_count",
                "expert_count",
                "changed_count",
                "added_count",
                "removed_count",
                "resume_available",
                "detail",
                "reason",
            ),
        )
        return compact

    @classmethod
    def _compact_graph_build(cls, update: dict[str, Any]) -> dict[str, Any]:
        compact = _copy_compact_fields(
            update,
            (
                "rebuilt",
                "success",
                "skill_count",
                "expert_count",
                "reused_count",
                "extracted_count",
                "removed_count",
                "edge_count",
                "diagnostics_count",
                "relation_reused_count",
                "relation_resolved_count",
                "version",
                "graph_created_at",
                "llm_total_tokens",
                "reason",
                "detail",
            ),
        )
        compact.setdefault("rebuilt", True)
        if compact["rebuilt"] is True:
            progress = cls._compact_build_progress(update.get("build_progress"))
            if progress:
                compact["build_progress"] = progress
            total_tokens = cls._llm_total_tokens(update.get("llm_token_usage"))
            if total_tokens > 0 and update.get("success") is not False:
                compact["llm_total_tokens"] = total_tokens
        return compact

    @staticmethod
    def _llm_total_tokens(token_usage: Any) -> int:
        if not isinstance(token_usage, dict):
            return 0
        total = token_usage.get("total")
        if not isinstance(total, dict):
            return 0
        try:
            return max(0, int(total.get("total_tokens") or 0))
        except (TypeError, ValueError):
            return 0

    @staticmethod
    def _compact_build_progress(progress: Any) -> dict[str, Any]:
        if not isinstance(progress, dict):
            return {}
        return _copy_compact_fields(
            progress,
            ("stage", "label", "percent", "status", "current", "total"),
        )

    async def plan(
        self,
        query: str,
        mode: str | None = None,
        candidate_skill_ids: list[str] | None = None,
        *,
        # LocalFunction binds the public tool schema's "type" keyword directly.
        type: str = "auto",  # pylint: disable=redefined-builtin
        candidate_ids: list[str] | None = None,
        inputs: list[dict[str, str]] | None = None,
    ) -> dict[str, Any]:
        if not self.is_enabled():
            return self._compact_plan_payload(
                self._disabled_payload("symphony_compose_graph")
            )
        query_text = str(query or "").strip()
        mode_text = str(mode or "").strip()
        kwargs: dict[str, Any] = {
            "mode": mode_text or None,
            "capability_type": type,
            "candidate_ids": normalize_candidate_ids(candidate_ids),
            "candidate_skill_ids": normalize_candidate_ids(candidate_skill_ids),
            "progress": current_tool_progress(),
        }
        if inputs:
            kwargs["inputs"] = inputs
        llm_kwargs, error = self._llm_config_kwargs("plan")
        if error is not None:
            return self._compact_plan_payload(error)
        kwargs.update(llm_kwargs)
        callback_context = _COMPOSE_CALLBACK_CONTEXT.get()
        if type == "auto" and callback_context is not None:
            kwargs["context"] = await self.planning_context(callback_context)
            prepared_route = getattr(callback_context, PREPARED_ROUTE_ATTR, None)
            if prepared_route is not None and kwargs["context"] is not None:
                kwargs["prepared_route"] = prepared_route
        payload = await self._call_service("plan", query_text, **kwargs)
        if isinstance(payload, dict):
            if callback_context is not None:
                setattr(callback_context, DISPATCH_GRAPH_ATTR, payload.get("planned_graph"))
                if "_planning_inputs" in payload:
                    setattr(callback_context, PLANNING_INPUTS_ATTR, tuple(payload["_planning_inputs"]))
            return self._compact_plan_payload(payload)
        return payload

    @staticmethod
    async def planning_context(ctx: Any, *, agent: Any = None, request_id: str = "") -> dict[str, Any] | None:
        agent = agent or ctx.extra.get("_symphony_host_agent") or ctx.agent
        configured_rails = getattr(agent, "configured_rails", None)
        if not callable(configured_rails):
            return None
        from jiuwenswarm.runtime.symphony.capabilities import _installed_expert_candidates

        skills = {}
        for rail in configured_rails():
            read_skills = getattr(rail, "get_skills_for_session", None)
            for skill in read_skills(ctx.session) if callable(read_skills) else ():
                skills[skill.name] = skill
        ordinary, packs = await asyncio.to_thread(_ordinary_skills, skills)
        manager = agent.ability_manager
        controls = {"skill_tool", "list_skill", "list_tools", "capability_search",
                    "task_tool", "subagent_spawn", "ask_user"}
        tools = [{"id": card.name, "name": card.name, "description": card.description}
                 for card in manager.list()
                 if isinstance(card, ToolCard) and card.name not in controls and not card.name.startswith("symphony_")]
        task = manager.get("task_tool")
        properties = (getattr(task, "input_params", None) or {}).get("properties", {})
        run = getattr(ctx.inputs, "run_context", None) or ctx.extra.get("run_context")
        extra = run.get("extra") if isinstance(run, Mapping) else getattr(run, "extra", None)
        selected = (extra or {}).get("skills") or []
        request_id = request_id or getattr(ctx, ROUTE_REQUEST_ID_ATTR, "")
        call_id = getattr(getattr(ctx.inputs, "tool_call", None), "id", "")
        experts = await _installed_expert_candidates()
        return {
            "request_id": str(request_id or call_id or ""),
            "skills": ordinary, "tools": tools,
            "experts": [{"id": item.descriptor.capability_id, "name": item.descriptor.name,
                         "description": item.descriptor.description}
                        for item in experts if item.descriptor.available],
            "required_skill_ids": [item for item in selected if item not in packs],
            "allow_experts": "plan_id" in properties,
        }

    @staticmethod
    def is_enabled(config: dict[str, Any] | None = None) -> bool:
        try:
            if config is None:
                return bool(load_symphony_config().orchestration.enabled)
            return bool(load_symphony_config(config).orchestration.enabled)
        except Exception as exc:  # noqa: BLE001
            logger.warning("failed to load Symphony config; tools disabled: %s", exc)
            return False

    def get_tools(self, config: dict[str, Any] | None = None, *, team_mode: bool = False) -> list[Tool]:
        from jiuwenswarm.agents.harness.common.tools.skillpack_toolkit import SkillPackToolkit

        if not self.is_enabled(config):
            return []

        def make_tool(
            name: str,
            description: str,
            input_params: dict[str, Any],
            func: Callable[..., Any],
            uses_internal_timeout: bool = False,
        ) -> Tool:
            card = ToolCard(
                id=name,
                name=name,
                description=description,
                input_params=input_params,
            )
            if uses_internal_timeout:
                card.call_timeout = None
            if name == "symphony_compose_graph":
                card.exposure = ToolExposure.DIRECT
                card.set_exposure_declared(True)
                return _ComposeGraphLocalFunction(card=card, func=func, team_mode=team_mode)
            return LocalFunction(card=card, func=func)

        return [
            make_tool(
                "symphony_read_graph",
                "Inspect whether the Skill relationship graph is available and up to date.",
                {"type": "object", "properties": {}},
                self.graph_status,
            ),
            make_tool(
                "symphony_refresh_graph",
                (
                    "Refresh the Skill relationship graph when Skills are added, removed, or changed. "
                    "If a result reports graph_build_timeout or manual_graph_build, "
                    "do not call this tool or symphony_compose_graph again in this round."
                ),
                {"type": "object", "properties": {}},
                self.refresh_graph,
                uses_internal_timeout=True,
            ),
            make_tool(
                "symphony_compose_graph",
                (
                    "Plan the user's task using the available capabilities. Call when orchestration is requested "
                    "or complex work needs planning. Omit type for automatic selection. Follow planned_graph "
                    "when present. On success without a graph, continue the task directly."
                ),
                {
                    "type": "object",
                    "properties": {
                        "query": {
                            "type": "string",
                            "description": "The user's original task, without retrieval commands or internal notes.",
                        },
                        "type": {
                            "type": "string",
                            "enum": ["auto", "skill", "expert"],
                            "default": "auto",
                            "description": (
                                "Default auto selects an execution strategy. Use skill for a Skill workflow or expert "
                                "for expert task assignments only when the user explicitly requests that kind of plan."
                            ),
                        },
                        "mode": {
                            "type": "string",
                            "enum": ["fast", "beam"],
                            "description": (
                                "Normally omit mode to use the session setting. For Skill workflows, fast suits "
                                "a short, clear workflow; beam explores several plausible paths."
                            ),
                        },
                        "candidate_ids": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": (
                                "Exact available capability IDs shortlisted for this task. With auto, selection is "
                                "limited to these candidates; omit to select from visible capabilities. "
                                "Include only relevant candidates."
                            ),
                        },
                        "candidate_skill_ids": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": "Legacy alias for candidate_ids when type=skill. Supply only one field.",
                        },
                        **({"inputs": PLANNING_INPUTS_SCHEMA} if supports_planning_inputs() else {}),
                    },
                    "required": ["query"],
                },
                self.plan,
                uses_internal_timeout=True,
            ),
        ] + SkillPackToolkit(self._service).get_tools(config)


def _copy_compact_fields(
    payload: dict[str, Any],
    keys: tuple[str, ...],
) -> dict[str, Any]:
    compact: dict[str, Any] = {}
    for key in keys:
        if key not in payload:
            continue
        value = payload[key]
        if value in (None, "", [], {}):
            continue
        compact[key] = value
    return compact
