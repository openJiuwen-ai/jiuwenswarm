"""Build a Minimal DeepAgentSpec without a Code or Work capability bundle."""
from __future__ import annotations

from functools import cache
from typing import Any

from openjiuwen.harness.schema.deep_agent_spec import (
    BuiltinToolSpec, DeepAgentSpec, ModelSpec, ProgressiveToolSpec,
    RailSpec, SysOperationSpec, WorkspaceSpec,
    register_rail_provider, register_tool_provider,
)

from jiuwenswarm.agents.harness.minimal.prompt import SYSTEM_PROMPT
from jiuwenswarm.common.eval_mode import is_eval_mode

TOOLS_PROVIDER = "jiuwenswarm.minimal.tools"
RAILS_PROVIDER = "jiuwenswarm.minimal.rails"
_TOOL_DECLARATION = BuiltinToolSpec(type=TOOLS_PROVIDER)
_RAIL_DECLARATION = RailSpec(type=RAILS_PROVIDER)


def _tools(_params: dict[str, Any], context: Any) -> list[Any]:
    return list(context.extras[TOOLS_PROVIDER])


def _rails(_params: dict[str, Any], context: Any) -> list[Any]:
    return list(context.extras[RAILS_PROVIDER])


@cache
def register_minimal_spec_providers() -> None:
    """Register process-wide provider declarations before a session is built."""
    register_tool_provider(TOOLS_PROVIDER, _tools)
    register_rail_provider(RAILS_PROVIDER, _rails)


def build_minimal_spec(
    *, model: Any, card: Any, sys_operation: SysOperationSpec,
    cwd: str, context_engine_config: Any, kv_cache_affinity_config: Any = None,
    max_iterations: int | None = None,
) -> DeepAgentSpec:
    """Keep the same explicit capabilities on creation and configuration reload."""
    register_minimal_spec_providers()
    return DeepAgentSpec(
        model=ModelSpec(model_client_config=model.model_client_config,
                        model_request_config=model.model_config),
        card=card,
        system_prompt=SYSTEM_PROMPT,
        tools=[_TOOL_DECLARATION.model_copy(update={"params": {}})],
        rails=[_RAIL_DECLARATION.model_copy(update={"params": {}})],
        workspace=WorkspaceSpec(root_path=cwd, language="en"),
        cwd=cwd, project_root=cwd, sys_operation=sys_operation,
        language="en", skills=[], subagents=[], mcps=[],
        enable_task_loop=False, enable_task_planning=False,
        enable_async_subagent=False, enable_subagent_runtime=False,
        add_general_purpose_agent=False, enable_skill_discovery=False,
        enable_security_rail=False, enable_model_anomaly_detection_rail=False,
        enable_tool_resilience_rail=False, enable_read_image_multimodal=not is_eval_mode(),
        enable_sys_operation=True, progressive_tool=ProgressiveToolSpec(enabled=False),
        auto_create_workspace=False, restrict_to_sandbox=True,
        context_engine_config=context_engine_config,
        kv_cache_affinity_config=kv_cache_affinity_config,
        max_iterations=max_iterations,
    )
