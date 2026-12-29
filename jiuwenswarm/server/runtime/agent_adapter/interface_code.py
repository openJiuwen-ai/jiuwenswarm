# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""JiuWenSwarm Code Adapter — code 模式配置驱动适配器.

继承 JiuWenSwarmDeepAdapter，重写 create_instance() 和 rails/tools 注册方法。
从 config.yaml::modes.code.rails/tools 读取配置列表，
通过 DeepAgentSpec + provider 构建 DeepAgent。

Code 模式独占逻辑全部收敛于此：
- LspRail、ProjectMemoryRail、CodingMemoryRail 等 code 专属 rail
- code_agent / explore_agent / plan_agent subagent 配置
- code 模式下 rail 生命周期（保留 SubagentRail、补充 ProjectMemoryRail 等）
"""

from __future__ import annotations

import asyncio
import logging
import os
from collections.abc import Iterator
from contextlib import contextmanager
from copy import copy, deepcopy
from functools import lru_cache, partial
from pathlib import Path
from typing import Any

from agent_gateway.common.mode_matrix import (
    NEW_AGENT_CODE_NORMAL,
    NEW_AGENT_CODE_PLAN,
    deprecate_mode,
    supports_single_agent_permission_profile,
)
from openjiuwen.core.foundation.llm import Model
from openjiuwen.core.foundation.store.base_embedding import EmbeddingConfig
from openjiuwen.core.runner import Runner
from openjiuwen.core.single_agent import AgentCard
from openjiuwen.harness.factory import apply_deep_agent_parts
from openjiuwen.harness.lsp import InitializeOptions
from openjiuwen.harness.prompts import resolve_language
from openjiuwen.harness.rails import AgentModeRail, LspRail, SysOperationRail
from openjiuwen.harness.rails import CodingMemoryRail as _BaseCodingMemoryRail
from openjiuwen.harness.rails.context_engineer.context_assemble_rail import (
    ContextAssembleRail,
)
from openjiuwen.harness.schema.build_context import (
    SYSTEM_PROMPT_SECTIONS_EXTRAS_KEY,
    BuildContext,
)
from openjiuwen.harness.schema.config import SubAgentConfig
from openjiuwen.harness.schema.deep_agent_spec import (
    DeepAgentSpec,
    SysOperationSpec,
    WorkspaceSpec,
)
from openjiuwen.harness.subagents.browser_agent import build_browser_agent_config
from openjiuwen.harness.subagents.code_agent import build_code_agent_config
from openjiuwen.harness.subagents.explore_agent import build_explore_agent_config
from openjiuwen.harness.subagents.plan_agent import build_plan_agent_config
from openjiuwen.harness.tools import (
    WebFetchWebpageTool,
    WebPaidSearchTool,
    is_paid_search_enabled,
)
from openjiuwen.harness.tools.worktree import WorktreeConfig, WorktreeRail

from jiuwenswarm.agents.harness.code import spec as code_agent_spec
from jiuwenswarm.agents.harness.common import spec as agent_spec
from jiuwenswarm.agents.harness.code.prompt.code_prompt_builder import (
    build_code_normal_sections,
    build_code_system_prompt,
)
from jiuwenswarm.agents.harness.code.rails import (
    CodeTaskPlanningRail,
    PlanApprovalInterruptRail,
)
from jiuwenswarm.agents.harness.common.a4p.execution_context import (
    AUTHORIZATION_EXECUTION_CONTEXTS,
)
from jiuwenswarm.agents.harness.common.browser_defaults import (
    DEFAULT_BROWSER_AGENT_MAX_ITERATIONS,
)
from jiuwenswarm.agents.harness.common.cua_defaults import (
    DEFAULT_CUA_AGENT_MAX_ITERATIONS,
    build_cua_agent_card,
    cua_model_rejects_images,
    resolve_cua_factory_options,
)
from jiuwenswarm.agents.harness.common.cua_factory import build_cua_agent_config
from jiuwenswarm.agents.harness.common.memory.config import (
    get_memory_mode,
    is_embed_enabled,
    is_memory_enabled,
)
from jiuwenswarm.agents.harness.common.memory.external_memory_config import (
    is_builtin_memory_allowed,
)
from jiuwenswarm.agents.harness.common.memory.jiuwen_rail_builder import (
    build_jiuwen_memory_rail,
    get_jiuwen_builtin_mode,
    get_jiuwen_memory_scope,
    is_jiuwen_builtin_memory,
    jiuwen_builtin_config_fingerprint,
)
from jiuwenswarm.agents.harness.common.rails import (
    ProjectMemoryRail,
    StructuredAskUserRail,
)
from jiuwenswarm.agents.harness.common.rails.interrupt.interrupt_helpers import (
    apply_permission_trusted_dirs,
)
from jiuwenswarm.agents.harness.common.rails.subagent_tool_activity_rail import (
    SubagentToolActivityRail,
)
from jiuwenswarm.agents.harness.common.subagent_roster import (
    SubagentRoster,
    supports_subagent_events,
)
from jiuwenswarm.agents.harness.common.tools import (
    SkillToolkit,
)
from jiuwenswarm.agents.harness.common.tools.acp_chat import acp_chat
from jiuwenswarm.agents.harness.common.tools.multimodal_config import (
    MULTIMODAL_TOOL_NAMES,
)
from jiuwenswarm.agents.harness.common.tools.tool_discovery_catalog import (
    apply_discovery_metadata,
)
from jiuwenswarm.agents.harness.common.tools.trusted_web_search import (
    TrustedWebFreeSearchTool,
)
from jiuwenswarm.common.agentos_runtime import is_agentos_runtime
from jiuwenswarm.common.coding_memory_paths import (
    resolve_coding_memory_project_name,
    resolve_project_coding_memory_dir,
)
from jiuwenswarm.common.config import get_config, get_evolution_auto_save_enabled, is_tool_retrieval_enabled
from jiuwenswarm.common.cua_config import is_cua_agent_enabled
from jiuwenswarm.common.eval_mode import is_eval_mode
from jiuwenswarm.common.paths import get_agent_workspace_dir
from jiuwenswarm.common.runtime_workspace import (
    resolve_bound_runtime_workspace_paths,
    resolve_runtime_workspace_paths,
)
from jiuwenswarm.common.task_loop_config import (
    resolve_task_loop_completion_timeout,
)
from jiuwenswarm.common.team_memory_binding import uses_jiuwen_team_memory
from jiuwenswarm.common.tool_ownership import (
    mark_stateless,
    register_tool,
    unregister_tool,
)
from jiuwenswarm.server.runtime.agent_adapter.code_agent_rail import CodeAgentRail
from jiuwenswarm.server.runtime.agent_adapter.code_graph_flags import (
    CodeGraphFlags,
    parse_source_volume_to_bytes,
    resolve_code_graph_flags,
)
from jiuwenswarm.server.runtime.agent_adapter.interface_deep import (
    _AGENT_CARD_ID,
    _CRON_TOOL_CHANNEL_ID,
    JiuWenSwarmDeepAdapter,
    _ContextEngineModelState,
    _deep_agent_context_engine_config_for_model,
    _deep_agent_kv_cache_affinity_config,
    _RailBuildInfo,
    parse_int,
    resolve_cron_execution_flag,
)
from jiuwenswarm.server.runtime.agent_adapter.permission_rail_group import (
    PERMISSION_GROUP_TYPES,
    PermissionRailGroup,
)
from jiuwenswarm.server.runtime.agent_adapter.statusline_setup_agent import (
    DEFAULT_STATUSLINE_SETUP_MAX_ITERATIONS,
    STATUSLINE_SETUP_AGENT_TYPE,
    build_statusline_setup_agent_config,
)
from jiuwenswarm.server.runtime.session.history_io import run_history_io

logger = logging.getLogger(__name__)


class _CodingMemoryToolWorkspace:
    """Expose the app-owned Coding Memory path to its dedicated tools only.

    ``Workspace.directories`` is materialized below the project root by
    openJiuwen's ``DirectoryBuilder`` and therefore only accepts relative
    project paths. Coding Memory is intentionally outside that tree. The
    dedicated tools only need ``get_node_path`` for path validation, so this
    narrow adapter keeps their storage path independent from the project
    workspace without widening filesystem access for command tools.
    """

    def __init__(self, coding_memory_dir: str) -> None:
        self._coding_memory_dir = coding_memory_dir

    def get_node_path(self, node_name: str) -> str | None:
        if node_name in {"memory", "coding_memory"}:
            return self._coding_memory_dir
        return None


class CodingMemoryRail(_BaseCodingMemoryRail):
    """Keep Coding Memory cold-start indexing out of the request path."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._manager_init_task: asyncio.Task[None] | None = None

    def _register_coding_memory_tools(self, agent: Any) -> None:
        """Bind Coding Memory tools to their system-owned storage directory."""

        if is_eval_mode():
            # Evaluation runs keep no coding memory, so its tools are not bound.
            return
        workspace = self.workspace
        self.workspace = _CodingMemoryToolWorkspace(self._coding_memory_dir)
        try:
            super()._register_coding_memory_tools(agent)
        finally:
            self.workspace = workspace

    async def before_invoke(self, ctx: Any) -> None:
        """Start manager initialization without delaying the user request."""
        if not self._manager_initialized and self._manager_init_task is None:
            self._manager_init_task = asyncio.create_task(
                self._initialize_manager_in_background(ctx),
                name="coding-memory-init",
            )

        self._recalled_content = None
        self._prefetch_task = None

        is_read_only = getattr(self, "_read_only_tools", False) or self._is_read_only(
            ctx.inputs
        )
        if not is_read_only and self._manager:
            query = self._extract_last_user_query(ctx)
            if query:
                self._prefetch_task = asyncio.create_task(self._auto_recall(query))

    async def _initialize_manager_in_background(self, ctx: Any) -> None:
        """Run the base initializer and record success or degraded state."""
        cancelled = False
        try:
            await self._init_coding_memory_manager(ctx)
        except asyncio.CancelledError:
            cancelled = True
            raise
        except Exception as exc:  # pragma: no cover - defensive
            logger.warning(
                "[CodingMemoryRail] background initialization failed: %s",
                exc,
            )
        finally:
            # A cancelled task may finish after uninit() and a new lifecycle
            # has started. Only the current task may update this rail state.
            if not cancelled and self._manager_init_task is asyncio.current_task():
                self._manager_initialized = True

    @staticmethod
    def _is_read_only(inputs: Any) -> bool:
        """Support callback inputs and lightweight test doubles."""
        value = getattr(inputs, "is_cron", False)
        return bool(value() if callable(value) else value)

    def uninit(self, agent: Any) -> None:
        """Cancel pending initialization before the rail is torn down."""
        task = self._manager_init_task
        self._manager_init_task = None
        if task is not None and not task.done():
            task.cancel()
        super().uninit(agent)


# ---------------------------------------------------------------------------
# Static plan mode system prompt note (KV-cache-friendly: same content every turn)
# Injected into system prompt so the model knows it's in plan mode BEFORE its
# first tool call. Without this, the model only sees a weak <system-reminder>
# in the user message and may execute code before calling enter_plan_mode.
# ---------------------------------------------------------------------------

_PLAN_MODE_SYSTEM_NOTE = """\
Plan mode is active. You must only plan — you must NOT make any modifications
(except to the plan file, after calling `enter_plan_mode`), must NOT run any
write operations (including mkdir, touch, rm, mv, cp, chmod, chown, dd, tee,
output redirection, file edits outside the plan file, or git commit/push/add),
and must NOT make any changes to the system. This constraint takes priority
over any other instructions you receive.

Read-only actions are allowed directly: you may read files and explore the
codebase, and run read-only commands (read_file, grep, list_files, glob, bash
for read-only operations such as gh pr list/view/diff or git status/diff/log).
Write operations and non-read-only tools are blocked by the runtime.

If you need to design an implementation approach and produce a plan, call
`enter_plan_mode` — it creates the plan file and gives you full plan mode
instructions. This is not required as your first action; you may gather
context with read-only tools first. Do NOT proceed to implement anything
until the user approves your plan via `exit_plan_mode`.
"""

# ---------------------------------------------------------------------------
# Plan mode instructions for enter_plan_mode tool_result
# instructions live in conversation, not system prompt
# ---------------------------------------------------------------------------

_ENTER_PLAN_MODE_INSTRUCTIONS_EN = """
## Entering Plan Mode

You are now in **plan mode**. You must only plan — you must not make any modifications (except to the plan file), must not run any non-read-only tools, and must not make any changes to the system. This constraint takes priority over any other instructions you receive.

### Available Tools (only)
- Read-only tools: read_file, grep, list_files, glob
- Plan file tools: write_file, edit_file (only .plans/<slug>.md)
- Interactive tools: ask_user
- Sub-agent tool: task_tool (dispatch explore_agent / plan_agent)
- Control tools: exit_plan_mode
- bash (read-only operations only; git write / mkdir / touch / rm are blocked)

### Prohibited Actions
- Do NOT use switch_mode to exit plan mode
- Do NOT edit any file except the plan file
- Do NOT execute git write operations (commit, push, add, merge, rebase, etc.)
- Do NOT use bash for write operations (mkdir, touch, rm, mv, etc.)
- Do NOT use todo_write, sessions_list, or other session management tools

### Plan Workflow

#### Phase 1: Initial Understanding
Goal: Gain a comprehensive understanding of the user's request by reading code and asking questions.
1. Focus on understanding existing architecture and patterns; identify relevant files and dependencies
2. Launch explore sub-agents via task_tool to efficiently explore the codebase
3. Quality over quantity — use the fewest agents possible

#### Phase 2: Design
Goal: Design the implementation approach.
1. Launch a plan sub-agent via task_tool, based on Phase 1 exploration results
2. Provide full background context in the agent prompt

#### Phase 3: Review
Goal: Review the Phase 2 plan to ensure alignment with user intent.
1. Read key paths named by the plan sub-agent and confirm they match the code
2. Use ask_user to clarify any unresolved questions with the user

#### Phase 4: Write Final Plan
Goal: Write the final plan to the plan file.
- Start with a Context section
- Include key file paths that need modification
- Reference reusable existing functions and tools
- Include a Verification section

#### Phase 5: End Planning Phase
Call exit_plan_mode to end the planning phase.

### Turn Ending Rules
Your turn can only end in one of these two ways:
1. Call ask_user to clarify requirements or ask the user to choose between options
2. Call exit_plan_mode to end the planning phase and request user approval

Do not end your turn without calling exit_plan_mode when planning is complete.
ask_user is only for clarifying requirements — do not use it for approval questions.
"""

_ENTER_PLAN_MODE_INSTRUCTIONS_RUNTIME_EN = """
## Entering Plan Mode

You are now in **plan mode**. You must only plan — you must not make any modifications (except to the plan file), must not run any non-read-only tools, and must not make any changes to the system. This constraint takes priority over any other instructions you receive.

### Available Tools (only)
- Read-only tools: read_file, grep, list_files, glob
- Plan file tools: write_file, edit_file (only .plans/<slug>.md)
- Interactive tools: ask_user
- Sub-agent tools: subagent_spawn, subagent_wait, subagent_list (dispatch explore_agent / plan_agent)
- Control tools: exit_plan_mode
- bash (read-only operations only; git write / mkdir / touch / rm are blocked)

### Prohibited Actions
- Do NOT use switch_mode to exit plan mode
- Do NOT edit any file except the plan file
- Do NOT execute git write operations (commit, push, add, merge, rebase, etc.)
- Do NOT use bash for write operations (mkdir, touch, rm, mv, etc.)
- Do NOT use todo_write, sessions_list, or other session management tools

### Plan Workflow

#### Phase 1: Initial Understanding
Goal: Gain a comprehensive understanding of the user's request by reading code and asking questions.
1. Focus on understanding existing architecture and patterns; identify relevant files and dependencies
2. Launch explore sub-agents via subagent_spawn; collect each result with subagent_wait in the same turn
3. Quality over quantity — use the fewest agents possible

#### Phase 2: Design
Goal: Design the implementation approach.
1. Launch a plan sub-agent via subagent_spawn, then subagent_wait, based on Phase 1 exploration results
2. Provide full background context in the agent prompt

#### Phase 3: Review
Goal: Review the Phase 2 plan to ensure alignment with user intent.
1. Read key paths named by the plan sub-agent and confirm they match the code
2. Use ask_user to clarify any unresolved questions with the user

#### Phase 4: Write Final Plan
Goal: Write the final plan to the plan file.
- Start with a Context section
- Include key file paths that need modification
- Reference reusable existing functions and tools
- Include a Verification section

#### Phase 5: End Planning Phase
Call exit_plan_mode to end the planning phase.

### Turn Ending Rules
Your turn can only end in one of these two ways:
1. Call ask_user to clarify requirements or ask the user to choose between options
2. Call exit_plan_mode to end the planning phase and request user approval

Do not end your turn without calling exit_plan_mode when planning is complete.
ask_user is only for clarifying requirements — do not use it for approval questions.
"""


def _code_enter_plan_instructions(config_base: dict[str, Any] | None = None) -> str:
    from jiuwenswarm.common.config import is_subagent_runtime_enabled

    cfg = get_config() if config_base is None else config_base
    if is_subagent_runtime_enabled(cfg):
        return _ENTER_PLAN_MODE_INSTRUCTIONS_RUNTIME_EN
    return _ENTER_PLAN_MODE_INSTRUCTIONS_EN

# ---------------------------------------------------------------------------
# Plan mode exit notification appended to exit_plan_mode tool_result.
# Explicitly tells the model it can now edit files. Without this, the model only sees
# MODE_INSTRUCTIONS removed from system prompt but receives no explicit signal.
# The tool_result this is appended to carries the whole plan text, so a mild
# "proceed with the plan" wording loses to that blob and the model just echoes the
# plan back and asks whether to start. Hence the explicit do-NOT-restate wording.
# ---------------------------------------------------------------------------

_EXIT_PLAN_MODE_NOTIFICATION = """\
<system-reminder>
The user approved this plan. Plan mode has ended and you are now in normal mode:
you can edit files, run write operations, and make changes to the system.

Start executing the first step now. Do NOT restate the plan and do NOT ask again
whether to begin — the user has already read and approved it. This turn's output
should be the work itself and its results. Use ask_user only if execution is
genuinely blocked.
</system-reminder>"""


# 名字 → 构建方法映射（rail/tool 名字与类方法名对照）
_RAIL_BUILD_NAMES: dict[str, str] = {
    "SysOperationRail": "_build_filesystem_rail",
    "FileSystemRail": "_build_filesystem_rail",     # 别名映射
    "SkillUseRail": "_build_skill_rail_via_config",
    "AvatarPromptRail": "_build_avatar_rail",
    "TaskPlanningRail": "_build_task_planning_rail",
    "SubagentRail": "_build_subagent_rail",
    "ContextAssembleRail": "_build_context_assemble_rail",
    "ContextProcessorRail": "_build_context_processor_rail",
    "SkillEvolutionRail": "_build_skill_evolution_rail_via_config",
    "ProjectMemoryRail": "_build_project_memory_rail",
    "CodingMemoryRail": "_build_legacy_coding_memory_rail",
    "JiuwenMemoryCodingRail": "_build_legacy_coding_memory_rail",
    "WorktreeRail": "_build_worktree_rail_via_config",
    "CodeAgentRail": "_build_code_agent_rail",
    "PlanApprovalInterruptRail": "_build_plan_approval_rail",
}

_EVAL_CODE_RAILS = frozenset({
    "_runtime_prompt_rail",
    "_code_filesystem_rail",
    "_stream_event_rail",
    "_context_processor_rail",
    "_agent_md_prompt_rail",
    "_code_task_planning_rail",
})
_TOOL_BUILD_NAMES: dict[str, str] = {
    "web_free_search": "_build_web_free_search_tool",
    "web_fetch_webpage": "_build_web_fetch_webpage_tool",
    "web_paid_search": "_build_paid_search_tool",
    "user_todos": "_build_user_todos_tool",
    "skill_toolkit": "_build_skill_toolkit",
    code_agent_spec.CODE_SKILL_RETRIEVAL_TOOLKIT: "_build_skill_retrieval_toolkit",
    "acp_chat": "_build_acp_chat_tool",
    "request_a4p_intent_authorization": "_build_a4p_tools",
}


def _resolve_coding_memory_dir(
    *,
    project_dir: str | None,
    agent_workspace_dir: str,
) -> str:
    """Resolve the app-owned CodingMemory directory scoped by project."""
    return resolve_project_coding_memory_dir(
        agent_workspace_dir=agent_workspace_dir,
        project_dir=project_dir,
    )


def create_coding_memory_rail(
    *,
    project_dir: str | None,
    agent_workspace_dir: str,
    config: dict[str, Any] | None,
) -> CodingMemoryRail:
    """Create CodingMemoryRail, falling back when embedding config is incomplete."""
    embed_config = config.get("embed") if isinstance(config, dict) else None
    embed_config = embed_config if isinstance(embed_config, dict) else {}
    if not is_embed_enabled(embed_config):
        embed_config = {}

    embed_api_key = embed_config.get("embed_api_key") or None
    embed_base_url = (
        embed_config.get("embed_base_url")
        or embed_config.get("embed_api_base")
        or ""
    )
    embed_model = embed_config.get("embed_model") or "text-embedding-v3"
    embedding_config_complete = bool(embed_api_key and embed_base_url and embed_model)
    if not embedding_config_complete:
        embed_api_key = None
        logger.warning(
            "[JiuwenSwarmCodeAdapter] CodingMemoryRail: incomplete embedding config; "
            "registering tools with memory fallback provider"
        )

    coding_memory_dir = _resolve_coding_memory_dir(
        project_dir=project_dir,
        agent_workspace_dir=agent_workspace_dir,
    )
    os.makedirs(coding_memory_dir, exist_ok=True)

    return CodingMemoryRail(
        coding_memory_dir=coding_memory_dir,
        embedding_config=EmbeddingConfig(
            model_name=embed_model,
            base_url=embed_base_url,
            api_key=embed_api_key,
        ),
        language="en",
    )


# ─── Plan mode allowed tools for code mode ──────────────────────────────
# Excludes switch_mode so the LLM cannot unilaterally exit plan mode.
# subagent_* entries are harmless when runtime is off (tools are not registered).

_CODE_PLAN_ALLOWED_TOOLS: list[str] = [
    "enter_plan_mode",
    "exit_plan_mode",
    "ask_user",
    "request_a4p_intent_authorization",
    "task_tool",
    "subagent_spawn",
    "subagent_wait",
    "subagent_list",
    "subagent_send_input",
    "subagent_close",
    "subagent_resume",
    "read_file",
    "pcs_search",
    "pcs_read",
    "grep",
    "list_files",
    "glob",
    "bash",
    "write_file",
    "edit_file",
    # Symphony is a planning capability. Keep the progressive-tool bridge
    # reachable in plan mode, then allow only the three graph operations when
    # the nested call re-enters AgentModeRail; unrelated deferred tools remain
    # blocked by this allow-list.
    "tool_search",
    "tool_call",
    "symphony_read_graph",
    "symphony_refresh_graph",
    "symphony_compose_graph",
]


class JiuwenSwarmCodeAdapter(JiuWenSwarmDeepAdapter):
    """Code 模式适配器 — 配置驱动注册 rails/tools.

    继承 JiuWenSwarmDeepAdapter，只重写：
    - create_instance(): 统一使用 DeepAgentSpec.build()，透传上下文引擎参数
    - _build_agent_rails(): 固定 Rails (含 LspRail/ProjectMemoryRail/CodingMemoryRail) + 从 config.yaml 读取动态 Rails
    - _get_tool_cards(): 从 config.yaml 读取动态 Tools
    - _build_configured_subagents(): 固定 explore_agent/plan_agent + 按配置启用 code_agent/browser_agent
    - _update_rails_for_mode(): code 模式 rail 生命周期
    - _update_runtime_config(): 保留 ProjectMemoryRail 语言同步
    """

    _subagent_runtime_supported = True
    _PLUGIN_RUNTIME_PROFILE = "code"
    _TTSE_BANK_PROFILE = "code"

    # 固定 Rails 名字集合 — 用于动态 Rails 去重
    _FIXED_RAIL_NAMES = frozenset({
        "RuntimePromptRail", "ResponsePromptRail", "WebResearchBudgetRail",
        "JiuSwarmStreamEventRail", "SecurityRail",
        "PermissionInterruptRail",
        "ContextProcessorRail",
        "SysOperationRail", "LspRail", "ProjectMemoryRail", "CodingMemoryRail", "JiuwenMemoryCodingRail",
        "TTSERail",  # Reserved: TTSE in code mode is provided by a plugin only.
        "MemoryForbiddenRail",
        "AgentModeRail", "StructuredAskUserRail", "ConfirmInterruptRail",
        "FileSystemRail",  # 别名
        "DesignRail",  # SDD 状态机（wave-1），受 modes.code.sdd.enabled 门控
        "SubagentRail",
        "SymphonyOrchestrationRail",
        # The AgentServer-owned Job Heartbeat Rail is always mounted above.
        # Treat a same-named resource entry as fixed so it cannot be mounted a
        # second time (or resolve to agent-core's deprecated RunKind rail).
        "HeartbeatRail",
        "SessionMessagingRouteRail",
    })

    def __init__(self) -> None:
        super().__init__()
        self._code_graph_sdk_available: bool | None = None
        self._code_graph_profile_rail: Any = None
        self._code_graph_settings: tuple[Any, ...] | None = None
        self._code_graph_warmup_task: asyncio.Task[Any] | None = None
        # Code 模式专属 rails — 父类不定义这些属性
        self._lsp_rail: LspRail | None = None
        self._project_memory_rail: ProjectMemoryRail | None = None
        self._agent_md_prompt_rail: Any | None = None
        self._coding_memory_rail: Any | None = None
        self._worktree_rail: WorktreeRail | None = None
        # 单点 source-of-truth, 让 sysop_builder 的"主写入根"分支
        # (project_dir vs get_agent_workspace_dir) 落到 code-agent 这一支。
        # 父类默认 False (deep agent → workspace), Code adapter override 成
        # True (code-agent → project_dir). 见
        # ``sysop_builder.build_filesystem_policy`` 中 line 545 附近的分支。
        self._is_code_agent: bool = True
        self._runtime_language_override: str | None = None
        self._force_english_runtime_prompt: bool = True
        self._channel_id: str | None = None
        self._code_agent_spec: DeepAgentSpec | None = None
        self._code_build_context: BuildContext | None = None
        self._code_spec_rails: list[Any] = []
        self._code_spec_config_snapshot: dict[str, Any] | None = None
        self._coding_memory_config_fingerprint: str | None = None
        self._coding_memory_binding: dict[str, Any] | None = None
        self._prepared_coding_memory_project: tuple[str, str] | None = None
        self._custom_code_spec_active: bool = False
        self._session_instance_spec: DeepAgentSpec | None = None
        self._session_instance_build_context: BuildContext | None = None
        self._session_instance_agent_definition: dict[str, Any] | None = None

    async def cleanup(self) -> None:
        if self._code_graph_warmup_task is not None:
            self._code_graph_warmup_task.cancel()
        await super().cleanup()

    def _auto_permission_profile_supported(self) -> bool:
        if self._is_cron_execution or not supports_single_agent_permission_profile(
            self._session_instance_mode, self._session_instance_sub_mode,
        ):
            return False
        spec = getattr(self, "_session_instance_spec", None)
        return spec is None or any(
            rail.type == code_agent_spec.CODE_RAIL_BUNDLE for rail in (spec.rails or [])
        )

    def _prepare_general_purpose_permission_update(self, expected, *, smart):
        # Code children own their definitions and resources; F01 updates only root rails.
        return self._instance.deep_config.subagents, self._general_purpose_rail_snapshot

    async def _isolate_permission_instance(self) -> None:
        self._permission_state.begin_permission_isolation()
        cleanup_failed = False
        # Providers can register owned tools before Spec.build returns an instance.
        artifacts = getattr(self._code_build_context, "artifacts", None)
        for tool in getattr(artifacts, "tools", ()):
            try:
                unregister_tool(tool)
            except BaseException as exc:
                cleanup_failed = True
                logger.error("[JiuwenSwarmCodeAdapter] isolated Spec tool cleanup failed: %s", exc)
        await super()._isolate_permission_instance()
        if cleanup_failed:
            self._permission_state.finish_cleanup(complete=False)

    async def _replace_permission_group(self, config_base, *, snapshot=None, profile=None):
        previous = {id(rail) for rail in self._code_spec_rails}
        kwargs = {"profile": profile} if profile is not None else {}
        await super()._replace_permission_group(config_base, snapshot=snapshot, **kwargs)
        self._code_spec_rails = [
            rail for rail in self._instance.configured_rails()
            if id(rail) in previous or isinstance(rail, PERMISSION_GROUP_TYPES)
        ]

    # ─── Language override ────────────────────────

    @staticmethod
    def _resolve_prompt_language() -> str:
        """Code mode always uses English for system prompts."""
        return "en"

    def _resolve_runtime_language(self) -> str:
        """Resolve runtime prompt language for code profile rails."""
        return self._runtime_language_override or "en"

    @contextmanager
    def _code_spec_config_scope(
        self,
        config_base: dict[str, Any],
    ) -> Iterator[None]:
        """Make one Spec snapshot authoritative while its providers run."""
        previous = self._code_spec_config_snapshot
        self._code_spec_config_snapshot = config_base
        try:
            yield
        finally:
            self._code_spec_config_snapshot = previous

    def _active_code_config(self) -> dict[str, Any]:
        """Return the active Spec snapshot, falling back to persisted config."""
        snapshot = getattr(self, "_code_spec_config_snapshot", None)
        if snapshot is not None:
            return snapshot
        return get_config()

    def _resolve_output_language(self) -> str:
        """Resolve user's preferred output language for runtime_state display.

        Distinct from prompt/runtime language (always "en" in code mode).
        Returns the normalized language code ("cn"/"en") based on
        preferred_language（企业 memo / 个人 yaml），so the Language section
        injected by RuntimePromptRail can instruct the LLM to respond in the
        user's chosen language.
        """
        from jiuwenswarm.common.i18n import (
            normalize_preferred_language,
            to_runtime_language,
        )
        from jiuwenswarm.enterprise.config.preferred_language import (
            resolve_preferred_language,
        )
        from jiuwenswarm.enterprise.edition import is_enterprise

        if is_enterprise():
            raw = resolve_preferred_language()
        else:
            config_base = self._active_code_config()
            raw = normalize_preferred_language(
                config_base.get("preferred_language")
            )
        mapped = to_runtime_language(raw)
        return resolve_language(mapped)

    def _resolve_cua_card_language(self) -> str:
        """The cua approval card is read by the user, so it follows the UI
        language rather than the English code-mode prompt language."""
        return self._resolve_output_language()

    def _session_instance_extra_create_kwargs(self) -> dict[str, Any]:
        """Propagate an explicit Spec through lazy root and session builds."""
        if self._session_instance_spec is not None:
            return {
                "spec": self._session_instance_spec,
                "build_context": self._session_instance_build_context,
            }
        if self._session_instance_agent_definition is not None:
            return {
                "agent_definition": dict(
                    self._session_instance_agent_definition
                )
            }
        return {}

    @staticmethod
    def _apply_runtime_agent_definition(
        spec: DeepAgentSpec,
        definition: dict[str, Any],
    ) -> DeepAgentSpec:
        """Overlay SDK identity fields on the complete product Code Spec.

        Starting from the configured product Spec preserves its permission,
        security, resilience, tool and extension rails. The declarative Agent
        changes identity, instructions and supported execution limits.
        Explicit tool lists are enforced after all startup providers register.
        """
        name = str(definition.get("name") or "").strip()
        instructions = str(definition.get("instructions") or "")
        if not name or not instructions.strip():
            raise ValueError("custom Agent name and instructions are required")

        card = spec.card or AgentCard(name=name, id=_AGENT_CARD_ID)
        card_updates: dict[str, Any] = {"name": name}
        description = definition.get("description")
        if isinstance(description, str) and description.strip():
            card_updates["description"] = description.strip()
        card = card.model_copy(deep=True, update=card_updates)

        base_prompt = str(spec.system_prompt or "").rstrip()
        instruction_prompt = instructions.strip()
        system_prompt = (
            f"{base_prompt}\n\n# Agent Instructions\n{instruction_prompt}"
            if base_prompt
            else instruction_prompt
        )
        from jiuwenswarm.runtime.tool_allowlist import apply_tool_policy_prompt

        system_prompt = apply_tool_policy_prompt(system_prompt, definition.get("tools", "*"))
        updates: dict[str, Any] = {
            "card": card,
            "system_prompt": system_prompt,
            "skills": list(definition.get("skills") or ()),
        }
        if definition.get("tools") != "*":
            # A delegated Agent could otherwise execute tools outside the
            # root's explicit list through its own ability manager.
            updates["subagents"] = []
        max_iterations = definition.get("max_iterations")
        if max_iterations is not None:
            updates["max_iterations"] = max_iterations
        return spec.model_copy(deep=True, update=updates)

    def _prepare_custom_code_build_context(
        self,
        build_context: BuildContext | None,
        config_base: dict[str, Any],
        react_config: dict[str, Any],
    ) -> BuildContext:
        """Create an isolated per-adapter context for a caller-supplied Spec."""
        if build_context is None:
            return code_agent_spec.CodeBuildContext(
                adapter=self,
                mode=getattr(self, "_session_instance_mode", None) or "code",
                config_base=deepcopy(config_base),
                react_config=deepcopy(react_config),
                tool_owner_id=self._tool_owner_id(),
                session_id=str(self._parent_session_id or ""),
                channel_id=self._channel_id,
                language=self._resolve_runtime_language(),
                project_dir=self._project_dir,
            )

        context = build_context.derive()
        context.extras = dict(context.extras)
        if context.project_dir is None:
            context.project_dir = self._project_dir
        if isinstance(context, code_agent_spec.CodeBuildContext):
            # Code contexts contain adapter/session-bound handles and mutable
            # build artifacts. Never share them between root/session builds.
            context.adapter = self
            context.config_base = deepcopy(context.config_base or config_base)
            context.react_config = deepcopy(context.react_config or react_config)
            context.tool_owner_id = self._tool_owner_id()
            context.session_id = str(self._parent_session_id or "")
            context.channel_id = self._channel_id
            context.mode = (
                getattr(self, "_session_instance_mode", None) or context.mode
            )
            context.artifacts = code_agent_spec.CodeBuildArtifacts()
            context.factories = {}
            context.spec_builder = None
            context.run_build = None
            context.output = None
        return context

    def _adopt_code_spec_model(self, model: Model) -> None:
        """Make the Spec model the adapter's default request model."""
        self._adopt_spec_model(model)
        model_name = self._default_model_name
        self._model_cache.clear()
        self._model_recipes = {}
        self._model_alias_to_key = {}
        self._model_cache[model_name] = model
        self._model_name_to_keys.clear()
        self._model_name_to_keys[model_name] = [model_name]

    def _activate_custom_spec_sys_operation(
        self,
        sys_operation_spec: SysOperationSpec,
    ) -> None:
        """Use a caller-declared SysOperation without taking ownership of it."""
        sys_operation = sys_operation_spec.resolve()
        if sys_operation is None:
            raise RuntimeError("custom code DeepAgentSpec sys_operation is unavailable")
        previously_retained = list(self._retained_sys_operation_ids)
        # An explicit Spec may reference a resource shared with another
        # harness. The caller owns that resource's lifetime; releasing an
        # adapter-local reference on cleanup could otherwise delete it while
        # the other harness is still using it.
        self._release_sys_operations(previously_retained)
        self._sys_operation = sys_operation
        self._sys_operation_card = sys_operation_spec.build_card()

    def _prepare_custom_code_spec(
        self,
        spec: DeepAgentSpec,
        *,
        model: Model | None,
        build_context: BuildContext,
    ) -> DeepAgentSpec:
        """Fill only missing product runtime fields on a custom Spec copy."""
        updates: dict[str, Any] = {}
        if spec.model is None:
            if model is None:
                raise RuntimeError("code DeepAgent model is not initialized")
            updates["model"] = agent_spec.model_spec(model)
        if spec.card is None:
            updates["card"] = AgentCard(name=self._agent_name, id=_AGENT_CARD_ID)
        if spec.workspace is None:
            live_workspace = build_context.workspace
            workspace_root = (
                getattr(live_workspace, "root_path", None)
                or self._agent_workspace_dir
                or "./"
            )
            updates["workspace"] = WorkspaceSpec(
                root_path=str(workspace_root),
                language=self._resolve_runtime_language(),
            )
        if spec.sys_operation is None:
            if self._sys_operation is None or self._sys_operation_card is None:
                raise RuntimeError("code DeepAgent sys_operation is not initialized")
            updates["sys_operation"] = SysOperationSpec(
                id=str(self._sys_operation.id),
                mode=self._sys_operation_card.mode,
                work_config=self._sys_operation_card.work_config,
                gateway_config=self._sys_operation_card.gateway_config,
            )
        if spec.language is None:
            updates["language"] = self._resolve_runtime_language()
        return spec.model_copy(deep=True, update=updates)

    def _collect_code_spec_tool_cards(self) -> list[Any]:
        """Collect tools materialized by either Code or standard providers."""
        context = self._code_build_context
        if isinstance(context, code_agent_spec.CodeBuildContext):
            cards = [
                tool.card
                for tool in context.artifacts.tools
                if getattr(tool, "card", None) is not None
            ]
        else:
            deep_config = getattr(self._instance, "deep_config", None)
            cards = list(getattr(deep_config, "tools", None) or [])
        return [apply_discovery_metadata(card) for card in cards]

    @staticmethod
    async def _compose_code_spec_subagents(
        spec: DeepAgentSpec,
        context: code_agent_spec.CodeBuildContext,
    ) -> DeepAgentSpec:
        """Let extension packages add or remove the spec's sub-agents before it is built."""
        if not supports_subagent_events():
            return spec
        from openjiuwen.harness.subagent_compose import compose_deep_agent_spec

        return await compose_deep_agent_spec(spec, context)

    async def _prepare_code_runtime_spec(
        self, spec: DeepAgentSpec, *, context: BuildContext, config_base: dict[str, Any],
    ) -> DeepAgentSpec:
        """Check tool ownership and prepare subagents and skill retrieval."""
        # Providers can overwrite live tools in Runner before the old rails are detached.
        if self._instance is not None and not self._custom_code_spec_active:
            names = code_agent_spec.extension_tool_names(spec)
            if names:
                agent_spec.validate_tool_ownership(self._instance, names)
        composed = spec
        if not getattr(context, "subagents_composed", False) and not getattr(context, "subagents_disabled", False):
            composed = await self._compose_code_spec_subagents(spec, context)
        await self._prepare_extension_skill_dirs(mode="code")
        await self._prepare_skill_retrieval_toolkit(config_base)
        return composed

    def _create_code_build_context(
        self, config_base: dict, config: dict, model: Model, definition: dict | None = None,
    ) -> code_agent_spec.CodeBuildContext:
        """Defer the Code spec builder until the build event or direct build."""
        bus = agent_spec.spec_event_bus() if self._session_instance_mode != "ptc" else None

        def build_code_spec(context: code_agent_spec.CodeBuildContext) -> DeepAgentSpec:
            spec, _ = self._build_code_spec_snapshot(config_base, config, model, context=context)
            return self._apply_runtime_agent_definition(spec, definition) if definition is not None else spec

        return code_agent_spec.CodeBuildContext(
            adapter=self, mode=self._session_instance_mode, session_id=str(self._parent_session_id or ""),
            channel_id=self._channel_id, tool_owner_id=self._tool_owner_id(),
            language=self._resolve_runtime_language(), project_dir=self._project_dir,
            extension_bus=bus, spec_builder=build_code_spec,
            subagents_disabled=definition is not None and definition.get("tools") != "*",
        )

    def _build_code_spec_snapshot(
        self,
        config_base: dict[str, Any],
        config: dict[str, Any],
        model: Model,
        *,
        context: code_agent_spec.CodeBuildContext | None = None,
    ) -> tuple[DeepAgentSpec, code_agent_spec.CodeBuildContext]:
        """Translate the current config.yaml snapshot into one code agent spec."""
        if self._sys_operation is None or self._sys_operation_card is None:
            raise RuntimeError("code DeepAgent sys_operation is not initialized")
        agent_card = AgentCard(name=self._agent_name, id=_AGENT_CARD_ID)
        context_model_state = _ContextEngineModelState(
            full_config=config_base,
            model_name=getattr(getattr(model, "model_config", None), "model_name", ""),
            model=model,
            config_base=config_base,
        )
        context_engine_config = _deep_agent_context_engine_config_for_model(
            config,
            model_state=context_model_state,
        )
        logger.debug(
            "[JiuwenSwarmCodeAdapter] ContextEngineConfig resolved: "
            "context_window_tokens=%s model_name=%s model_context_window_tokens=%s",
            context_engine_config.context_window_tokens,
            context_engine_config.model_name,
            context_engine_config.model_context_window_tokens,
        )
        if (
            getattr(self, "_single_use_evaluation", False)
            and hasattr(context_engine_config, "enable_iteration_checkpoint")
        ):
            context_engine_config = context_engine_config.model_copy(update={"enable_iteration_checkpoint": False})
        graph_profile = "off" if is_eval_mode() else self._code_graph_flags(config_base).root_prompt_profile
        spec, build_context = code_agent_spec.convert_code_config_to_deep_agent_spec(
            context=context,
            adapter=self,
            config_base=config_base,
            react_config=config,
            model=model,
            card=agent_card,
            system_prompt=build_code_system_prompt(code_graph_profile=graph_profile),
            workspace_root=(
                str(self._permission_workspace_root)
                if self._auto_permission_enabled_for_config(
                    config_base.get("permissions"), composition_scope="single_agent",
                ) else self._agent_workspace_dir
            ),
            project_dir=self._project_dir,
            sys_operation=self._sys_operation,
            language=context.language if context is not None else self._resolve_runtime_language(),
            context_engine_config=context_engine_config,
            kv_cache_affinity_config=_deep_agent_kv_cache_affinity_config(
                config_base, model
            ),
            enable_read_image_multimodal=(
                self._resolve_enable_read_image_multimodal(config)
            ),
            completion_timeout=resolve_task_loop_completion_timeout(config),
            session_id=str(self._parent_session_id or ""),
            channel_id=self._channel_id,
            sys_operation_card=self._sys_operation_card,
            mode=self._session_instance_mode,
            reuse_owned_config=(
                type(self) is JiuwenSwarmCodeAdapter  # pylint: disable=huawei-unidiomatic-typecheck
                and not self._custom_code_spec_active
            ),
        )
        if getattr(self, "_single_use_evaluation", False):
            from openjiuwen.core.sys_operation import OperationMode

            from jiuwenswarm.server.runtime.agent_adapter.sysop_builder import (
                TurnOperationSpec,
            )

            if self._sys_operation_card.mode == OperationMode.LOCAL:
                spec.sys_operation = TurnOperationSpec.bind(self._sys_operation_card, self._sys_operation)
        if self._uses_direct_code_base_prompt():
            build_context.extras[SYSTEM_PROMPT_SECTIONS_EXTRAS_KEY] = build_code_normal_sections(
                code_graph_profile=graph_profile,
            )
        return spec, build_context

    def _uses_direct_code_base_prompt(self) -> bool:
        return (
            deprecate_mode(getattr(self, "_session_instance_mode", None)) == NEW_AGENT_CODE_NORMAL
            and not getattr(self, "_custom_code_spec_active", False)
            and not getattr(self, "_code_team_member", False)
            and self._client_app_package(getattr(self, "_parent_session_id", None)) is None
        )

    # ─── 初始化 ──────────────────────────────

    async def create_instance(
        self,
        config: dict[str, Any] | None = None,
        *,
        mode: str = "code",
        sub_mode: str = None,
        spec: DeepAgentSpec | None = None,
        build_context: BuildContext | None = None,
        agent_definition: dict[str, Any] | None = None,
    ) -> None:
        if self._permission_state.permission_isolated:
            raise RuntimeError("permission_session_isolated")
        try:
            await self._create_instance(
                config, mode=mode, sub_mode=sub_mode, spec=spec,
                build_context=build_context, agent_definition=agent_definition,
            )
        except BaseException:
            await self.close_moa_runtime(suppress_errors=True)
            if self._uses_smart_permission_lifecycle(self._config_base_cache or {}):
                await self._isolate_permission_instance()
            raise

    async def _create_instance(
        self,
        config: dict[str, Any] | None = None,
        *,
        mode: str = "code",
        sub_mode: str = None,
        spec: DeepAgentSpec | None = None,
        build_context: BuildContext | None = None,
        agent_definition: dict[str, Any] | None = None,
    ) -> None:
        """Build Code mode from config.yaml or a caller-supplied DeepAgentSpec.

        ``config`` always carries product runtime overrides such as channel and
        project directory. When ``spec`` is omitted, the existing config.yaml
        conversion path remains authoritative. When supplied, the Spec defines
        the agent and ``build_context`` is forwarded to its providers.
        """
        if spec is not None and not isinstance(spec, DeepAgentSpec):
            raise TypeError("spec must be a DeepAgentSpec")
        if build_context is not None and not isinstance(build_context, BuildContext):
            raise TypeError("build_context must be a BuildContext")
        if spec is None and build_context is not None:
            raise ValueError("build_context requires a custom spec")
        if spec is not None and agent_definition is not None:
            raise ValueError("spec and agent_definition are mutually exclusive")
        if agent_definition is not None and not isinstance(agent_definition, dict):
            raise TypeError("agent_definition must be a dict")
        if spec is not None:
            # Treat caller input like config.yaml: snapshot it at the API
            # boundary so later caller mutations cannot change deferred root
            # or future per-session builds.
            spec = spec.model_copy(deep=True)

        # Propagate create params to per-session child adapters (see
        # JiuWenSwarmDeepAdapter._get_or_create_session_adapter).  The parent
        # deep adapter sets these fields; code mode must do the same or every
        # chat turn spawns a session adapter with project_dir=None → default
        # coding_memory/.
        self._session_instance_config = dict(config or {}) if isinstance(config, dict) else None
        self._session_instance_mode = mode
        self._session_instance_sub_mode = sub_mode
        self._session_instance_spec = spec
        self._session_instance_build_context = build_context
        self._session_instance_agent_definition = (
            deepcopy(agent_definition) if agent_definition is not None else None
        )
        self._custom_code_spec_active = (
            spec is not None or agent_definition is not None
        )
        # Channel id drives the MCP load strategy (see the init gate below and
        # JiuWenSwarmDeepAdapter._sync_mcp_servers_for_runtime): TUI loads the
        # global-default set on init, web loads nothing. Mirror the deep
        # adapter so session children inherit it via _new_session_scoped_adapter.
        self._channel_id = str(
            (config or {}).get("channel_id") if isinstance(config, dict) else ""
            or ""
        ).strip() or getattr(self, "_channel_id", "")

        self._is_cron_execution = resolve_cron_execution_flag(
            channel_id=self._channel_id,
            is_session_scoped=self._is_session_scoped_adapter,
            config=config,
        )

        await self.set_checkpoint()

        self._instance_overrides = dict(config or {}) if isinstance(config, dict) else {}
        if "moa_enabled" in self._instance_overrides and not isinstance(self._instance_overrides["moa_enabled"], bool):
            raise ValueError("moa_enabled must be a boolean")
        if "moa_model_enabled" in self._instance_overrides and not isinstance(
            self._instance_overrides["moa_model_enabled"], bool,
        ):
            raise ValueError("moa_model_enabled must be a boolean")
        eval_mode = is_eval_mode()
        config_base = get_config()
        config_base = self._session_permission_config(config_base)
        if self._instance_overrides.get("run_permissions_enabled"):
            config_base = deepcopy(config_base)
            config_base["permissions"] = {
                **(config_base.get("permissions") or {}), "enabled": True,
            }
        self._config_base_cache = config_base.copy()
        if not eval_mode:
            self._refresh_multimodal_configs(config_base)
        config = config_base.get('react', {}).copy()
        self._config_cache = config.copy()
        self._agent_name = self._instance_overrides.get(
            "agent_name", config.get("agent_name", "main_agent")
        )
        if (
            spec is not None
            and spec.card is not None
            and "agent_name" not in self._instance_overrides
        ):
            self._agent_name = spec.card.name
        if agent_definition is not None:
            self._agent_name = agent_definition["name"]
        self._project_dir = self._instance_overrides.get(
            "project_dir", config.get("project_dir")
        )
        # _workspace_dir: 项目上下文路径，用于 Workspace(root_path)、LspTool 等需要项目目录的组件。
        # 优先使用 project_dir（LspTool sandbox 校验需要）。
        self._workspace_dir = (
            self._project_dir
            or config.get("workspace_dir")
            or str(get_agent_workspace_dir())
        )
        # _agent_workspace_dir: agent 数据存储路径，始终指向系统 workspace，
        # 用于 coding_memory、todo文件等不应写入用户项目目录的数据。
        self._agent_workspace_dir = str(get_agent_workspace_dir())
        self._runtime_workspace_dir = self._project_dir
        if self._uses_smart_permission_lifecycle(config_base):
            self._prepare_permission_workspace_binding()
        self._permission_workspace_root = self._resolve_permission_workspace_root()
        self._platform_trusted_root = Path(get_agent_workspace_dir()).resolve(strict=False)

        self._dreaming_mode = "code"

        if self._skip_own_instance_build():
            code_agent_spec.register_code_spec_providers()
            if not self._custom_code_spec_active and not eval_mode:
                graph_profile = self._code_graph_flags(config_base).root_prompt_profile
                build_code_system_prompt(code_graph_profile=graph_profile)
                modes = config_base.get("modes")
                mode_config = modes.get("code") if isinstance(modes, dict) else None
                if isinstance(mode_config, dict):
                    rails = mode_config.get("rails") or ()
                    tools = mode_config.get("tools") or ()
                    if isinstance(rails, (list, tuple)) and all(isinstance(name, str) for name in rails):
                        self._compile_configured_rails(tuple(rails))
                    if isinstance(tools, (list, tuple)) and all(isinstance(name, str) for name in tools):
                        code_agent_spec.compile_code_tool_names(tuple(tools), True, True)
            # Root adapter 不建 instance（DeepAdapter 同款逻辑）。web channel 在此
            # 后台预热 connected MCP 的进程级缓存，首轮对话 reconcile 命中缓存不重
            # spawn。fire-and-forget，不挂会话。
            if (
                not eval_mode
                and getattr(self, "_channel_id", "") == "web"
                and not self._is_session_scoped_adapter
            ):
                self._start_mcp_prewarm()
            return

        model: Model | None = None
        from jiuwenswarm.server.runtime.model_group_failover import resolve_model_group_mode

        group_mode = resolve_model_group_mode(
            self._instance_overrides.get("moa_config_snapshot") or config_base,
            self._instance_overrides.get("moa_model_selection"),
            mode=self._session_instance_mode,
            is_cron=self._is_cron_execution_session(self._parent_session_id),
            moa_model_enabled=self._instance_overrides.get("moa_model_enabled"),
        )
        if group_mode != "none":
            model = await self._prepare_moa_for_build(config_base)
        else:
            self._moa_enabled = False
            await self.close_moa_runtime()
            if spec is None or spec.model is None:
                model = self._create_model(config_base)

        # 权限护栏由 openjiuwen PermissionInterruptRail + ToolPermissionHost 接管；
        # 无需初始化 jiuwenswarm 内置 PermissionEngine（已弃用）。

        if spec is not None and spec.sys_operation is not None:
            self._activate_custom_spec_sys_operation(spec.sys_operation)
        else:
            sys_operation = self._create_sys_operation()
            if sys_operation is None:
                raise RuntimeError(
                    "sys_operation is not available, maybe task is not running"
                )
            self._sys_operation = sys_operation

        if self._uses_smart_permission_lifecycle(config_base):
            epoch, global_layer, effective = self._capture_permission_version()
            config_base = {**config_base, "permissions": global_layer}
            self._config_base_cache = config_base.copy()
            self._permission_state.stage_pending_permission_capture(epoch, effective)

        declared = None
        if spec is None:
            if model is None:
                raise RuntimeError("code DeepAgent model is not initialized")
            ctx = self._create_code_build_context(config_base, config, model, agent_definition)
        else:
            code_agent_spec.register_code_spec_providers()
            ctx = self._prepare_custom_code_build_context(build_context, config_base, config)
            declared = self._prepare_custom_code_spec(spec, model=model, build_context=ctx)
            if isinstance(ctx, code_agent_spec.CodeBuildContext):
                ctx.artifacts.effective_spec = declared

        # Permission isolation also needs this owner if a provider fails mid-build.
        self._code_build_context = ctx
        ctx.moa = self._moa_runtime.config if self._moa_runtime is not None else None
        fixed_group_model = self._fixed_model_group_model() is not None

        async def compose_spec(declaration: DeepAgentSpec) -> DeepAgentSpec:
            if fixed_group_model:
                declaration = declaration.model_copy(update={"model": agent_spec.model_spec(model)})
            self._code_agent_spec = declaration
            if isinstance(ctx, code_agent_spec.CodeBuildContext):
                ctx.artifacts.effective_spec = declaration
            return await self._prepare_code_runtime_spec(declaration, context=ctx, config_base=config_base)

        if isinstance(ctx, code_agent_spec.CodeBuildContext):
            self._instance = await agent_spec.build_deepagent(ctx, compose_spec=compose_spec)
        else:
            # A caller may supply an SDK BuildContext without Swarm build artifacts.
            if declared is None:
                raise TypeError("Expected CodeBuildContext for the default Code declaration")
            composed_spec = await compose_spec(declared)
            self._instance = composed_spec.build(ctx)
        self._instance.inherit_subagent_execution_environment = True
        code_agent_spec.prepare_code_subagent_environment(self._code_build_context)
        if fixed_group_model:
            self._apply_model_to_react_agent(model, session_id=self._parent_session_id)
        elif spec is not None:
            built_model = getattr(self._instance.deep_config, "model", None)
            if built_model is not None:
                self._adopt_code_spec_model(built_model)
        elif isinstance(ctx, code_agent_spec.CodeBuildContext) and "model" in ctx.artifacts.changed_fields:
            self._adopt_spec_model(self._instance.deep_config.model)
        # DeepAgentSpec in the pinned agent-core revision does not yet expose
        # tool_owner_id. Set it before rail initialization so every rail-owned
        # stateful tool keeps the existing per-session registration namespace.
        tool_owner_id = str(
            getattr(self._code_build_context, "tool_owner_id", "")
            or self._tool_owner_id()
        )
        self._instance.deep_config.tool_owner_id = tool_owner_id
        self._instance.ability_manager.set_owner_id(tool_owner_id)
        self._code_spec_rails = list(self._instance.configured_rails())
        await self._finish_product_rails()
        # Reloads never sync a caller-supplied Spec's tools, so the multimodal
        # config refresh must not track and rewrite them either.
        self._set_multimodal_runtime_state(
            self._code_build_context.artifacts.tools
            if not self._custom_code_spec_active
            and isinstance(self._code_build_context, code_agent_spec.CodeBuildContext)
            else []
        )
        self._tool_cards = self._collect_code_spec_tool_cards()
        # Symphony is configured outside modes.code.tools. Reuse the same
        # canonical capability sync as reload, and do it before rail startup so
        # the first ProgressiveTool index already contains the graph tools.
        # A caller-supplied Spec remains authoritative and receives no implicit
        # tools from the product config.
        if spec is None:
            self._sync_symphony_tools_for_runtime(config_base)

        # Mirror the deep adapter's progressive-disclosure takeover: the spec's
        # ProgressiveToolSpec armed AbilityManager's deferred assignment and
        # queued openjiuwen's bundled ProgressiveToolRail; swap it for our
        # ToolRetrievalPromptRail before ensure_initialized consumes the
        # pending queue. The shared startup path also restores the optimized
        # search tool when evaluation skips the regular Code tool bundle.
        self._prepare_startup_tool_retrieval(config_base)
        if self._uses_direct_code_base_prompt():
            attachment_manager = getattr(self._instance, "prompt_attachment_manager", None)
            if attachment_manager is not None:
                attachment_manager.group_after_user_message = True

        await self._initialize_built_instance(agent_definition)
        names = code_agent_spec.extension_tool_names(self._code_agent_spec) if spec is None else set()
        if names:
            try:
                agent_spec.validate_tool_ownership(self._instance, names)
            except ValueError:
                if not self._uses_smart_permission_lifecycle(config_base):
                    await self.cleanup()
                    self._instance = self._code_build_context = self._code_agent_spec = None
                raise
        if not eval_mode:
            await self._prepare_coding_project_memory(config_base)

        # 修正 .agent_history 写入路径：openjiuwen 文件工具默认将
        # .agent_history 写到 Workspace.root_path（即项目目录），
        # 这里覆写为 agent 系统 workspace，避免污染用户项目目录。
        for rail in getattr(self._instance, '_registered_rails', []):
            for tool in getattr(rail, 'tools', []) or []:
                if hasattr(tool, '_workspace_path'):
                    setattr(tool, '_workspace_path', self._agent_workspace_dir)
        initial_workspace = self._project_dir or self._agent_workspace_dir
        if self._enable_auto_permission:
            paths = self._require_permission_workspace_binding()
            initial_workspace = str(paths.runtime_workspace_root)
            self._instance.deep_config.cwd = str(paths.cwd)
            self._instance.deep_config.project_root = initial_workspace
        self._seed_runtime_cwd(
            str(self._require_permission_workspace_binding().cwd)
            if self._enable_auto_permission else initial_workspace,
            workspace=initial_workspace,
        )

        setattr(self._instance, "_jiuwenswarm_adapter_mode", "code")
        setattr(
            self._instance,
            "_jiuwenswarm_code_project_dir",
            initial_workspace,
        )
        setattr(
            self._instance,
            "_jiuwenswarm_project_dir",
            initial_workspace,
        )

        # Code multimodal tools consume the cached model configs through their
        # configured builders; context_engine_config and completion_timeout are
        # supplied through the Spec.

        # Cron tools belong to the agent's standing toolset, not to any one
        # request; build them here so the first turn does not pay for it either.
        # Evaluation runs do not schedule work (see DeepAdapter's
        # _ensure_cron_tools_registered) and skip the registration entirely.
        if not eval_mode:
            self._ensure_cron_tools_registered(self._parent_session_id)
        self._registered_mcp_server_ids.clear()
        self._registered_mcp_servers.clear()
        # MCP load strategy by channel (see JiuWenSwarmDeepAdapter.create_instance):
        # TUI loads the global-default set (config.yaml ∪ state.json enabled) on init;
        # web loads nothing (session-level via chat.send's ``mcp`` field).
        if not eval_mode and getattr(self, "_channel_id", "") not in {"web", "process_cli"}:
            await self._register_mcp_servers_from_config(config_base, tag="code")
        logger.info("[JiuwenSwarmCodeAdapter] 初始化完成: agent_name=%s", self._agent_name)

        # 恢复已激活的 harness packages（skills, rails, tools）——与 DeepAdapter
        # create_instance 对齐，否则 code 模式新建实例时不携带已激活扩展。
        if not eval_mode:
            await self._load_active_packages()
            await self.load_user_rails()
            await self._sync_code_graph(config_base)
        if self._enable_auto_permission:
            if self._instance.is_initialized is not True:
                await self._instance.ensure_initialized()
            expected = PermissionRailGroup(
                self._permission_rail, self._root_permission_queue_rail,
                self._root_context_rail, self._root_permission_completion_rail,
                self._stream_event_rail, self._code_ask_user_rail,
            )
            expected.verify(
                self._instance, smart=True, queue=self._root_permission_queue,
                sys_operation=self._sys_operation,
            )
            self._permission_state.publish(self._permission_state.pending_permission_epoch)
            if self._capture_permission_version()[0] != self._permission_state.permission_epoch:
                await self.reload_agent_config(config_base, reload_scopes={"permissions"})
        self._permission_state.clear_pending_permission()

    async def _ensure_instance_initialized_off_loop(self) -> None:
        """Initialize Code rails on a worker thread to keep the session loop responsive."""
        loop = asyncio.get_running_loop()
        instance = self._instance
        initialization = loop.run_in_executor(
            None, lambda: asyncio.run(instance.ensure_initialized()),
        )
        if not self._enable_auto_permission:
            await initialization
        else:
            try:
                await asyncio.shield(initialization)
            except BaseException:
                # Cancellation leaves the worker running. Isolate the session before
                # waiting for its last registration, then let cleanup release the tools.
                self._permission_state.begin_permission_isolation()
                while not initialization.done():
                    try:
                        await asyncio.shield(initialization)
                    except asyncio.CancelledError:
                        continue
                    except BaseException:
                        break
                if not initialization.cancelled():
                    initialization.exception()
                raise

    def _capture_code_spec_rail_attributes(
        self,
        rails: list[Any],
    ) -> dict[str, Any]:
        """Capture adapter attributes that point at Spec-owned rails."""
        rail_ids = {id(rail) for rail in rails}
        return {
            name: value
            for name, value in vars(self).items()
            if id(value) in rail_ids
        }

    async def _rollback_code_spec_reload(
        self,
        *,
        previous_config: Any,
        previous_rails: list[Any],
        previous_rail_attributes: dict[str, Any],
        previous_context: code_agent_spec.CodeBuildContext | None,
        previous_extension_tool_names: set[str],
        external_rail_ids: set[int],
        candidate_rails: list[Any],
        candidate_context: code_agent_spec.CodeBuildContext | None,
    ) -> None:
        """Best-effort rollback after the live Spec replacement has started."""
        if self._instance is None:
            return

        if candidate_context is not None:
            for tool in candidate_context.artifacts.tools:
                try:
                    unregister_tool(tool)
                except Exception as exc:  # noqa: BLE001
                    logger.warning(
                        "[JiuwenSwarmCodeAdapter] rollback candidate tool "
                        "cleanup failed: %s",
                        exc,
                    )

        if previous_context is not None:
            for tool in previous_context.artifacts.tools:
                try:
                    register_tool(tool, previous_context.tool_owner_id)
                except Exception as exc:  # noqa: BLE001
                    logger.warning(
                        "[JiuwenSwarmCodeAdapter] rollback tool restore failed: %s",
                        exc,
                    )

        if previous_config is not None:
            try:
                rollback_config = copy(previous_config)
                # None skips reconciliation, leaving the first package's tools installed.
                if (
                    candidate_context is not None and candidate_context.artifacts.tools
                    and rollback_config.tools is None
                ):
                    rollback_config.tools = []
                # External package/user rails were never removed and must not
                # participate in DeepAgent's full-replacement branch.
                rollback_config.rails = []
                self._instance.configure(rollback_config)
                if previous_context is not None and previous_extension_tool_names:
                    previous_tools = (
                        tool for tool in previous_context.artifacts.tools
                        if tool.card.name in previous_extension_tool_names
                    )
                    agent_spec.refresh_extension_tool_cards(self._instance, previous_tools)
                # configure() re-queues the bundled ProgressiveToolRail
                # whenever progressive_tool_enabled is True; re-drop so the
                # rollback does not resurrect the engine disclosure.
                self._drop_pending_progressive_tool_rail()
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "[JiuwenSwarmCodeAdapter] rollback config restore failed: %s",
                    exc,
                )

        previous_rail_ids = {id(rail) for rail in previous_rails}
        for rail in list(self._instance.configured_rails()):
            if id(rail) in external_rail_ids or id(rail) in previous_rail_ids:
                continue
            try:
                await self._instance.unregister_rail(rail)
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "[JiuwenSwarmCodeAdapter] rollback candidate rail cleanup "
                    "failed: %s",
                    exc,
                )

        candidate_rail_ids = {id(rail) for rail in candidate_rails}
        for name, value in list(vars(self).items()):
            if (
                id(value) in candidate_rail_ids
                and name not in previous_rail_attributes
            ):
                setattr(self, name, None)
        for name, value in previous_rail_attributes.items():
            setattr(self, name, value)

        configured_ids = {
            id(rail) for rail in self._instance.configured_rails()
        }
        for rail in previous_rails:
            if id(rail) in configured_ids:
                continue
            try:
                await self._instance.register_rail(rail)
                configured_ids.add(id(rail))
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "[JiuwenSwarmCodeAdapter] rollback previous rail restore "
                    "failed: %s",
                    exc,
                )

        try:
            await self._instance.ensure_initialized()
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "[JiuwenSwarmCodeAdapter] rollback initialization failed: %s",
                exc,
            )

    def _align_code_multimodal_tool_records(self) -> None:
        """Mirror multimodal-only reload results into the Spec-owned tool records.

        A full Spec reload retires only tools listed in the previous
        ``deep_config.tools``, and its rollback re-registers the previous build
        context's tools, so both records must follow the live registrations.
        """
        active_tools = self._get_multimodal_tools()
        context = self._code_build_context
        if isinstance(context, code_agent_spec.CodeBuildContext):
            retained_tools = []
            for tool in context.artifacts.tools:
                card_name = getattr(getattr(tool, "card", None), "name", None)
                if card_name not in MULTIMODAL_TOOL_NAMES:
                    retained_tools.append(tool)
            context.artifacts.tools = retained_tools + active_tools
        deep_config = getattr(self._instance, "deep_config", None)
        if deep_config is not None:
            deep_config.tools = [
                card
                for card in getattr(deep_config, "tools", None) or []
                if getattr(card, "name", None) not in MULTIMODAL_TOOL_NAMES
            ] + [tool.card for tool in active_tools]

    def _sync_multimodal_tools_for_runtime(self) -> bool:
        """Use Work capability rules while preserving caller-supplied Specs."""
        if self._custom_code_spec_active:
            return True
        synced = super()._sync_multimodal_tools_for_runtime()
        self._align_code_multimodal_tool_records()
        return synced

    def _reconcile_tool_retrieval_rails_after_spec_reload(
        self,
        config_base: dict[str, Any] | None = None,
    ) -> None:
        """Take back tool disclosure after a spec-rebuild reload.

        ``apply_deep_agent_parts`` re-queues the spec-armed bundled
        ProgressiveToolRail (``progressive_tool_enabled`` stays True to keep
        the deferred whitelist armed), and a bundled copy registered by an
        earlier reload is treated as an external rail that never retires.
        With bundled search, reapply the main agent's attachment-catalogue
        policy before the fresh rail initializes, just as on initial create.
        For sessions still running our profile (frozen on ∧ switch on) strip
        every bundled copy (pending and registered) so ``ensure_initialized``
        only keeps our ToolRetrievalPromptRail. The gate matches the
        runtime syncs (``_tool_retrieval_tools_enabled_for_runtime``): a
        session frozen off keeps its bundled rail — its handover is the
        session rebuild at the next acquire, never mid-reload surgery that
        would mount ours just to unmount it a step later.

        Ours is queued before the strip: when the build fails the bundled
        rail stays as the disclosure owner instead of leaving the session
        with neither system.
        """

        if not is_tool_retrieval_enabled(config_base or self._config_base_cache):
            # A fresh bundled rail defaults to an inline System directory.
            # Restore only the built-in profile; the shared create-path gate
            # preserves custom Specs and leaves the optimized handover alone.
            self._drop_pending_progressive_tool_rail()
            return

        if not self._tool_retrieval_tools_enabled_for_runtime(
            config_base or self._config_base_cache
        ):
            return
        instance = getattr(self, "_instance", None)
        if instance is None:
            return
        try:
            from openjiuwen.harness.rails.progressive_tool_rail import (
                ProgressiveToolRail,
            )

            from jiuwenswarm.agents.harness.common.rails.tool_retrieval_prompt_rail import (
                ToolRetrievalPromptRail,
            )

            if not instance.find_rails_by_type((ToolRetrievalPromptRail,)):
                if self._register_tool_retrieval_prompt_rail() is None:
                    return
            removed = instance.strip_rails_by_type((ProgressiveToolRail,))
            if removed:
                logger.debug(
                    "[JiuwenSwarmCodeAdapter] stripped %d bundled "
                    "ProgressiveToolRail(s) on spec reload",
                    removed,
                )
        except Exception:
            logger.warning(
                "[JiuwenSwarmCodeAdapter] tool retrieval rail reconcile on "
                "spec reload failed",
                exc_info=True,
            )

    async def _reload_agent_config(
        self,
        config_base: dict[str, Any] | None = None,
        env_overrides: dict[str, Any] | None = None,
        target_session_id: str | None = None,
        reload_scopes: set[str] | None = None,
        *,
        permission_notification: bool = False,
    ) -> None:
        """Hot-apply a newly generated DeepAgentSpec to the existing code agent."""
        scope_set = set(reload_scopes) if reload_scopes else set()
        if scope_set == {"multimodal"}:
            await super()._reload_agent_config(
                config_base,
                env_overrides,
                target_session_id=target_session_id,
                reload_scopes=scope_set,
                permission_notification=permission_notification,
            )
            return
        target_sid = str(target_session_id or "").strip() or None
        if self._is_session_scoped_adapter and target_sid:
            own_sid = self._session_adapter_key(self._parent_session_id)
            if own_sid != self._session_adapter_key(target_sid):
                logger.debug(
                    "[JiuwenSwarmCodeAdapter] skip scoped reload for unrelated "
                    "session: target=%s self=%s",
                    target_sid,
                    own_sid,
                )
                return

        previous_profile = self._skill_retrieval_build_profile(getattr(self, "_config_base_cache", None))
        if self._custom_code_spec_active:
            # A caller-supplied Spec is the agent definition. Persisted config
            # may still refresh runtime caches, but it must not silently
            # replace the live Spec. Explicit Spec replacement is a separate
            # API concern.
            config_base = await self._apply_reload_config_snapshot(
                config_base,
                env_overrides,
            )
            await self._cancel_skill_retrieval_build_after_reload(previous_profile, config_base)
            await self._fan_out_reload_to_session_adapters(
                config_base,
                env_overrides,
                target_sid,
                permission_notification=permission_notification,
            )
            logger.info(
                "[JiuwenSwarmCodeAdapter] config reload kept caller-supplied "
                "DeepAgentSpec unchanged"
            )
            return

        if self._instance is None:
            await super()._reload_agent_config(
                config_base,
                env_overrides,
                target_session_id=target_sid,
                reload_scopes=scope_set,
                permission_notification=permission_notification,
            )
            return

        previous_config_cache = dict(self._config_cache)
        previous_config_base_cache = dict(
            getattr(self, "_config_base_cache", {}) or {}
        )
        previous_agent_name = self._agent_name
        previous_model_state = {
            "_model_recipes": dict(getattr(self, "_model_recipes", {}) or {}),
            "_model_alias_to_key": dict(getattr(self, "_model_alias_to_key", {}) or {}),
            "_global_index_to_cache_key": dict(getattr(self, "_global_index_to_cache_key", {}) or {}),
            "_model_id_to_key": dict(getattr(self, "_model_id_to_key", {}) or {}),
            "_model_group_cache": dict(getattr(self, "_model_group_cache", {}) or {}),
            "_kernel_identity": getattr(self, "_kernel_identity", None),
            "_model": self._model,
            "_last_resolved_model": getattr(self, "_last_resolved_model", None),
            "_model_client_config": self._model_client_config,
            "_model_request_config": self._model_request_config,
            "_default_model_name": self._default_model_name,
            "_last_models_config_fingerprint": (
                self._last_models_config_fingerprint
            ),
        }
        previous_model_cache = dict(self._model_cache)
        previous_model_name_to_keys = {
            name: list(keys) for name, keys in self._model_name_to_keys.items()
        }
        previous_spec = self._code_agent_spec
        previous_context = self._code_build_context
        previous_extension_tool_names = code_agent_spec.extension_tool_names(previous_spec)
        previous_spec_rails = list(self._code_spec_rails)
        previous_spec_rail_ids = {id(rail) for rail in previous_spec_rails}
        previous_rail_attributes = self._capture_code_spec_rail_attributes(
            previous_spec_rails
        )
        previous_tool_cards = list(self._tool_cards or [])
        previous_deep_config = getattr(self._instance, "deep_config", None)
        previous_coding_memory_rail = self._coding_memory_rail
        previous_coding_memory_state = (
            self._coding_memory_config_fingerprint, self._coding_memory_binding,
        )
        previous_runtime_tool_state = {
            "_paid_search_tool": self._paid_search_tool,
            "_paid_search_registered": self._paid_search_registered,
            "_skill_retrieval_tools": list(self._skill_retrieval_tools),
            "_skill_retrieval_tools_registered": (
                self._skill_retrieval_tools_registered
            ),
        }
        external_rail_ids = {
            id(rail)
            for rail in self._instance.configured_rails()
            if id(rail) not in previous_spec_rail_ids
        }

        replacement_started = False
        candidate_rails: list[Any] = []
        new_spec: DeepAgentSpec | None = None
        new_context: code_agent_spec.CodeBuildContext | None = None
        try:
            config_base = await self._apply_reload_config_snapshot(
                config_base,
                env_overrides,
            )
            config = self._config_cache.copy()
            if self._uses_smart_permission_lifecycle(config_base):
                self._prepare_permission_workspace_binding()
                self._permission_workspace_root = self._require_permission_workspace_binding().runtime_workspace_root
            model = self._create_model(config_base)
            if self._is_session_scoped_adapter:
                await self._try_init_a2x_client(config_base, reload=True)
                self._sync_a2x_runtime_state()

            self._agent_name = self._instance_overrides.get(
                "agent_name",
                config.get("agent_name", "main_agent"),
            )
            new_context = self._create_code_build_context(
                config_base, config, model, self._session_instance_agent_definition,
            )
            if self._moa_runtime is not None:
                new_context.moa = self._moa_runtime.config
            parts = await agent_spec.resolve_reload_parts(
                new_context,
                compose_spec=partial(self._prepare_code_runtime_spec, context=new_context, config_base=config_base),
            )
            new_spec = new_context.artifacts.effective_spec
            code_agent_spec.prepare_code_subagent_environment(new_context)
            candidate_rails = list(parts.rails)
            parts.config.tool_owner_id = new_context.tool_owner_id
            # The SDK skips reconciliation on None. An explicit removal must retire the last card.
            changed = new_context.artifacts.changed_fields
            previous_changes = (
                previous_context.artifacts.changed_fields
                if isinstance(previous_context, code_agent_spec.CodeBuildContext) else ()
            )
            edited_tools = "tools" in changed or "tools" in previous_changes
            if (edited_tools or previous_extension_tool_names) and parts.config.tools is None:
                parts.config.tools = []
            use_spec_model = "model" in changed and self._fixed_model_group_model() is None
            if not use_spec_model:
                parts.config.model = self._model if self._enable_auto_permission else model
            omitted_fields, reload_fingerprints = (
                self._omit_unchanged_reload_fields(parts.config)
            )

            # Only retire resources owned by the previous Spec. User rails,
            # active packages and request-selected equipment stay mounted.
            replacement_started = True
            reused_coding_rail = (
                previous_coding_memory_rail
                if type(previous_coding_memory_rail).__name__ == "JiuwenMemoryCodingRail"
                and any(rail is previous_coding_memory_rail for rail in candidate_rails)
                else None
            )
            # Retire a reused memory rail last, then remount it synchronously
            # below before async initialization can close its idle provider.
            for rail in sorted(previous_spec_rails, key=lambda item: item is reused_coding_rail):
                await self._instance.unregister_rail(rail)

            # The previous Spec rails were retired explicitly above. An empty
            # config rail list keeps external rails out of DeepAgent's full
            # replacement branch; apply_deep_agent_parts queues candidate rails.
            parts.config.rails = []
            try:
                apply_deep_agent_parts(self._instance, parts)
                # Restore the model and prompt on the SDK's copy for the next rollback.
                if omitted_fields and self._instance.deep_config is not parts.config:
                    self._restore_omitted_reload_fields(self._instance.deep_config, omitted_fields)
                if reused_coding_rail is not None:
                    reused_coding_rail.init(self._instance)
            finally:
                self._restore_omitted_reload_fields(
                    parts.config,
                    omitted_fields,
                )

            # apply_deep_agent_parts 把 spec 武装的 bundled ProgressiveToolRail
            # 重新排进 pending；优化开关开启时在 ensure_initialized 消费队列前
            # 统一摘除（含此前 reload 已注册的副本），并确保我们的
            # ToolRetrievalPromptRail 在位。
            self._reconcile_tool_retrieval_rails_after_spec_reload(config_base)
            await self._instance.ensure_initialized()
            # A newly selected rail can expose its tools only during init.
            names = code_agent_spec.extension_tool_names(new_spec)
            if names:
                agent_spec.validate_tool_ownership(self._instance, names)
            await self._prepare_coding_project_memory()
            await self._sync_tool_retrieval_prompt_rail_for_runtime(config_base)
            # Keep the last await before publishing the new Spec inside the rollback boundary.
            await self._cancel_skill_retrieval_build_after_reload(previous_profile, config_base)
        except (Exception, asyncio.CancelledError):
            self._config_cache = previous_config_cache
            self._config_base_cache = previous_config_base_cache
            self._agent_name = previous_agent_name
            for name, value in previous_model_state.items():
                setattr(self, name, value)
            self._model_cache.clear()
            self._model_cache.update(previous_model_cache)
            self._model_name_to_keys.clear()
            self._model_name_to_keys.update(previous_model_name_to_keys)
            self._code_agent_spec = previous_spec
            self._code_build_context = previous_context
            self._code_spec_rails = previous_spec_rails
            self._tool_cards = previous_tool_cards
            self._coding_memory_rail = previous_coding_memory_rail
            (self._coding_memory_config_fingerprint,
             self._coding_memory_binding) = previous_coding_memory_state
            for name, value in previous_runtime_tool_state.items():
                setattr(self, name, value)
            if previous_config_base_cache:
                self._refresh_multimodal_configs(previous_config_base_cache)

            if replacement_started:
                await self._rollback_code_spec_reload(
                    previous_config=previous_deep_config,
                    previous_rails=previous_spec_rails,
                    previous_rail_attributes=previous_rail_attributes,
                    previous_context=previous_context,
                    previous_extension_tool_names=previous_extension_tool_names,
                    external_rail_ids=external_rail_ids,
                    candidate_rails=candidate_rails,
                    candidate_context=new_context,
                )
            else:
                if new_context is not None:
                    for tool in new_context.artifacts.tools:
                        try:
                            unregister_tool(tool)
                        except Exception as cleanup_exc:  # noqa: BLE001
                            logger.warning(
                                "[JiuwenSwarmCodeAdapter] rollback candidate "
                                "tool cleanup failed: %s",
                                cleanup_exc,
                            )
                candidate_rail_ids = {id(rail) for rail in candidate_rails}
                for name, value in list(vars(self).items()):
                    if (
                        id(value) in candidate_rail_ids
                        and name not in previous_rail_attributes
                    ):
                        setattr(self, name, None)
                for name, value in previous_rail_attributes.items():
                    setattr(self, name, value)
                # Only a validated spec can have replaced tools in Runner.
                if (
                    new_context is not None
                    and new_context.artifacts.effective_spec is not None
                    and previous_context is not None
                ):
                    for tool in previous_context.artifacts.tools:
                        try:
                            register_tool(tool, previous_context.tool_owner_id)
                        except Exception as cleanup_exc:  # noqa: BLE001
                            logger.warning(
                                "[JiuwenSwarmCodeAdapter] rollback tool restore "
                                "failed: %s",
                                cleanup_exc,
                            )
            raise

        if new_spec is None or new_context is None:
            raise RuntimeError(
                "[JiuwenSwarmCodeAdapter] reload produced a None spec or context"
            )
        self._commit_reload_fingerprints(reload_fingerprints)
        if previous_context is not None and (edited_tools or previous_extension_tool_names):
            current_ids = {card.id for card in parts.config.tools or ()}
            for tool in previous_context.artifacts.tools:
                card = getattr(tool, "card", None)
                if card is not None and card.id not in current_ids and Runner.resource_mgr.get_tool(card.id) is tool:
                    unregister_tool(tool)
        if use_spec_model:
            self._adopt_spec_model(self._instance.deep_config.model)
        elif "model" in previous_changes:
            self._last_resolved_model = self._model
        self._code_agent_spec = new_spec
        self._code_build_context = new_context
        self._set_multimodal_runtime_state(new_context.artifacts.tools)
        self._code_spec_rails = [
            rail
            for rail in self._instance.configured_rails()
            if id(rail) not in external_rail_ids
        ]
        if previous_coding_memory_rail is not self._coding_memory_rail:
            close = getattr(previous_coding_memory_rail, "aclose", None)
            if callable(close):
                await close()
        active_spec_rail_ids = {id(rail) for rail in self._code_spec_rails}
        for name, previous_value in previous_rail_attributes.items():
            if (
                getattr(self, name, None) is previous_value
                and id(previous_value) not in active_spec_rail_ids
            ):
                setattr(self, name, None)
        self._sync_active_evolution_review_agent_after_reload()
        if not self._permission_state.permission_update_in_progress:
            self._set_active_evolution_auto_save(get_evolution_auto_save_enabled(config_base))

        # Reconcile capability groups which are configured outside
        # modes.code.tools, then merge their cards with the Spec-owned set.
        previous_spec_tool_names = {
            tool.card.name
            for tool in (previous_context.artifacts.tools if previous_context else [])
            if getattr(tool, "card", None) is not None
        }
        with self._code_spec_config_scope(config_base):
            self._sync_paid_search_tool_for_runtime()
            self._sync_symphony_tools_for_runtime(config_base)
            self._sync_skill_retrieval_tools_for_runtime(config_base)
            await self._sync_skill_retrieval_prompt_rail_for_runtime(config_base)
            self._sync_tool_retrieval_tools_for_runtime(config_base)

        new_spec_tool_cards = [
            tool.card
            for tool in new_context.artifacts.tools
            if getattr(tool, "card", None) is not None
        ]
        managed_tool_names = previous_spec_tool_names | {
            card.name for card in new_spec_tool_cards
        }
        runtime_tool_cards = [
            card
            for card in (self._tool_cards or [])
            if card.name not in managed_tool_names
        ]
        self._tool_cards = []
        for card in [*new_spec_tool_cards, *runtime_tool_cards]:
            self._append_tool_card(card)

        for rail in getattr(self._instance, "_registered_rails", []):
            for tool in getattr(rail, "tools", []) or []:
                if hasattr(tool, "_workspace_path"):
                    setattr(tool, "_workspace_path", self._agent_workspace_dir)

        await self._sync_mcp_servers_for_runtime(config_base, tag="code.reload")
        await self._load_active_packages()
        await self.load_user_rails()
        await self._sync_code_graph(config_base)

        await self._fan_out_reload_to_session_adapters(
            config_base,
            env_overrides,
            target_sid,
            permission_notification=permission_notification,
        )
        try:
            await self._handle_memory_rail_by_config(self._last_mode or "code")
        except Exception as exc:
            logger.warning(
                "[JiuwenSwarmCodeAdapter] memory rail refresh on spec reload "
                "failed: %s",
                exc,
            )

        logger.info(
            "[JiuwenSwarmCodeAdapter] 配置已通过 DeepAgentSpec 热更新，未重建实例"
        )

    # ─── Rails 构建 ──────────────────────────

    @staticmethod
    def _is_compact_code_prompt_mode(mode: str) -> bool:
        """Keep Code prompt compaction enabled for both Code and PTC Code."""
        return mode == "ptc" or deprecate_mode(mode) in (
            NEW_AGENT_CODE_NORMAL,
            NEW_AGENT_CODE_PLAN,
        )

    @classmethod
    @lru_cache(maxsize=16)
    def _compile_configured_rails(cls, names: tuple[str, ...]) -> tuple[tuple[str, str | None, str], ...]:
        """Resolve declarations without binding rail instances or session state."""
        return tuple(
            (name, _RAIL_BUILD_NAMES.get(name), f"_dynamic_{name}")
            for name in names if name not in cls._FIXED_RAIL_NAMES
        )

    def _build_agent_rails(
            self,
            config: dict[str, Any],
            config_base: dict[str, Any],
            *,
            mode: str = "code",
    ) -> list[Any]:
        """Build rails for code mode: fixed rails + dynamic rails from config.

        Code 模式固定包含 LspRail、ProjectMemoryRail、CodingMemoryRail。plan 相关
        的 rails 同样固定挂载，不按子模式分叉。
        """
        from jiuwenswarm.agents.harness.common.rails.permissions._auto_permission.code_tool_bindings import (
            register_lsp_read_semantics,
        )
        register_lsp_read_semantics()
        self._enable_auto_permission = (
            not is_eval_mode()
            and self._auto_permission_enabled_for_config(
                config_base.get("permissions", {}), composition_scope="single_agent",
            )
        )
        group = None
        if self._enable_auto_permission:
            group = self._permission_group_bindings(self._build_session_permission_group(
                config_base, smart=True,
                installed_permissions=self._permission_state.pending_installed_permissions,
                model_name=self._default_model_name,
                workspace_root=self._permission_workspace_root,
            ))
        else:
            self._root_permission_queue_rail = None
            self._root_context_rail = None
            self._root_permission_completion_rail = None
        # Fixed Code rails retain their existing ownership and order.
        compact_prompt = (
            self._is_compact_code_prompt_mode(mode)
            and not getattr(self, "_code_team_member", False)
            and not getattr(self, "_custom_code_spec_active", False)
            and getattr(self, "_session_instance_agent_definition", None) is None
        )
        rail_infos = [
            _RailBuildInfo("_runtime_prompt_rail", self._build_runtime_prompt_rail),
            _RailBuildInfo("_web_research_budget_rail", self._build_web_research_budget_rail),
            _RailBuildInfo("_response_prompt_rail", self._build_response_prompt_rail),
            _RailBuildInfo("_skill_retrieval_prompt_rail", self._build_skill_retrieval_prompt_rail),
            _RailBuildInfo(
                "_symphony_orchestration_rail",
                self._build_symphony_orchestration_rail,
                {"compact": compact_prompt},
            ),
            _RailBuildInfo("_stream_event_rail", self._build_stream_event_rail),
            _RailBuildInfo("_security_rail", self._build_security_rail),
            _RailBuildInfo(
                "_ssas_rail",
                self._build_ssas_rail,
                {"config_base": config_base},
            ),
            _RailBuildInfo("_heartbeat_rail", self._build_heartbeat_rail),
            _RailBuildInfo(
                "_session_messaging_route_rail",
                self._build_session_messaging_route_rail,
            ),
            # cron budget rail（issue #5018 L3/L4）：code adapter 同样承接
            # cron 会话（create_instance 解析 cron 执行标志），缺此条则 mode=code
            # 的 cron run 无迭代/墙钟软收敛护栏，L3/L4 对该路径静默失效。
            # rail 本体对交互请求恒 no-op。
            _RailBuildInfo("_cron_budget_rail", self._build_cron_budget_rail),
            _RailBuildInfo("_lsp_rail", self._build_lsp_rail_via_config),
            _RailBuildInfo("_project_memory_rail", self._build_project_memory_rail, {
                "compact": compact_prompt,
            }),
            *([_RailBuildInfo("_permission_rail", lambda: group["_permission_rail"])]
              if group is not None else self._permission_interrupt_rail_infos(config_base)),
            _RailBuildInfo("_code_filesystem_rail", self._build_filesystem_rail),
            _RailBuildInfo("_cron_storage_rail", self._build_cron_storage_rail),
            _RailBuildInfo("_agent_md_prompt_rail", self._build_agent_md_prompt_rail),
            _RailBuildInfo("_coding_memory_rail", self._build_legacy_coding_memory_rail),
            _RailBuildInfo("_memory_forbidden_rail", self._build_memory_forbidden_rail),
            _RailBuildInfo(
                "_code_agent_mode_rail",
                self._build_agent_mode_rail,
                {
                    "config_base": config_base,
                    "compact": compact_prompt and not self._uses_direct_code_base_prompt(),
                },
            ),
            _RailBuildInfo("_code_plan_pre_permission_rail", self._build_plan_pre_permission_rail),
            _RailBuildInfo("_code_ask_user_rail", self._build_structured_ask_user_rail),
            _RailBuildInfo(
                "_code_confirm_interrupt_rail",
                self._build_confirm_interrupt_rail,
                {"tool_names": ["switch_mode"]},
            ),
            _RailBuildInfo("_context_processor_rail", self._build_context_processor_rail),
            _RailBuildInfo(
                "_eternal_conversation_rail", self._build_eternal_conversation_rail
            ),
            _RailBuildInfo("_code_task_planning_rail", self._build_code_task_planning_rail),
            _RailBuildInfo("_code_agent_rail", self._build_code_agent_rail),
            _RailBuildInfo("_code_plan_approval_rail", self._build_plan_approval_rail),
            _RailBuildInfo("_design_rail", self._build_design_rail),
            _RailBuildInfo(
                "_subagent_rail",
                self._build_subagent_rail,
                {"config_base": config_base},
            ),
            _RailBuildInfo(
                "_cua_delegation_approval_rail",
                self._build_cua_delegation_approval_rail,
            ),
        ]
        if mode == "ptc":
            from jiuwenswarm.agents.harness.ptc.rail import PTCRail

            rail_infos.append(
                _RailBuildInfo("_ptc_rail", lambda: PTCRail(profile="code", language="en"))
            )

        # 动态 Rails — 从 config.yaml::modes.code.rails 读取
        # 跳过已在固定列表中的 rail，避免重复注册
        mode_config = config_base.get("modes", {}).get("code", {})
        configured_rails = mode_config.get("rails") or []

        for rail_name, method_name, attr_name in self._compile_configured_rails(tuple(configured_rails)):
            if method_name is None:
                if rail_name == "MemoryRail":
                    logger.warning(
                        "[JiuwenSwarmCodeAdapter] MemoryRail is not supported in code mode; "
                        "use CodingMemoryRail instead. Skipping",
                    )
                else:
                    logger.warning(
                        "[JiuwenSwarmCodeAdapter] Unknown rail name in config: %s, skipping",
                        rail_name,
                    )
                continue
            method = getattr(self, method_name, None)
            if method is None:
                logger.warning(
                    "[JiuwenSwarmCodeAdapter] Build method %s not found, skipping",
                    method_name,
                )
                continue
            options = {"catalog_attachment": compact_prompt} if rail_name == "SkillUseRail" else {}
            rail_infos.append(_RailBuildInfo(attr_name, method, options))
            logger.debug(
                "[JiuwenSwarmCodeAdapter] Dynamic rail %s queued from config",
                rail_name,
            )

        if group is not None:
            rail_infos = [
                _RailBuildInfo(info.attr_name, lambda rail=group[info.attr_name]: rail)
                if info.attr_name in group else info for info in rail_infos
            ]
            rail_infos[:0] = [
                _RailBuildInfo("_root_permission_queue_rail", lambda: group["_root_permission_queue_rail"]),
                _RailBuildInfo("_root_context_rail", lambda: group["_root_context_rail"]),
            ]
            index = next(i for i, info in enumerate(rail_infos) if info.attr_name == "_permission_rail")
            rail_infos.insert(index + 1, _RailBuildInfo(
                "_root_permission_completion_rail", lambda: group["_root_permission_completion_rail"],
            ))
        if is_eval_mode():
            rail_infos = [
                info for info in rail_infos
                if info.attr_name in _EVAL_CODE_RAILS
            ]
        rails = self._instantiate_rails(rail_infos, config_base)
        if group is not None:
            self._validate_required_agent_rails(
                rails, queue_rail=group["_root_permission_queue_rail"],
                completion_rail=group["_root_permission_completion_rail"],
                root_context_rail=group["_root_context_rail"],
                stream_event_rail=group["_stream_event_rail"],
                permission_rail=group["_permission_rail"],
            )
        # Evaluation pins the whole Code Graph stack off (root prompt profile
        # is forced to "off" at the system prompt), so the on-root profile rail
        # must not leak back in here after the eval rail filter.
        if not is_eval_mode() and self._code_graph_flags(config_base).on_root:
            self._code_graph_profile_rail = self._build_code_graph_profile_rail(config_base)
            rails.append(self._code_graph_profile_rail)
        return rails

    # ─── Code 专属 Rail 构建 ────────────────

    def _code_graph_flags(self, config_base: dict[str, Any] | None) -> CodeGraphFlags:
        """agent_os flags, enabled only in the AgentOS deployment."""
        if not is_agentos_runtime():
            return CodeGraphFlags()
        flags = resolve_code_graph_flags(config_base)
        if not flags.enabled:
            return flags
        if self._code_graph_sdk_available is None:
            try:
                from openjiuwen.core.retrieval.code_graph.manager import (
                    get_code_graph_manager,  # noqa: F401
                )
                from openjiuwen.core.retrieval.code_graph.models import CodeGraphConfig  # noqa: F401
                from openjiuwen.harness.rails.code_graph_profile_rail import (
                    CodeGraphProfileRail,  # noqa: F401
                )
            except ImportError:
                self._code_graph_sdk_available = False
                logger.warning("[CodeGraph] SDK lacks Code Graph support; using text search")
            else:
                self._code_graph_sdk_available = True
        return flags if self._code_graph_sdk_available else CodeGraphFlags()

    def _resolve_code_graph_cache_dir(self, raw_cache: object) -> str:
        """Port agent_os: relative paths follow the existing agent workspace."""
        workspace = self._agent_workspace_dir or self._project_dir
        base = Path(workspace) if workspace else Path.cwd()
        path = Path(str(raw_cache)).expanduser() if raw_cache else Path(".code_graph_cache")
        return str((path if path.is_absolute() else base / path).resolve())

    def _build_code_graph_config(self, config_base: dict[str, Any] | None) -> Any:
        """Port agent_os's config construction without a separate coordinator."""
        from openjiuwen.core.retrieval.code_graph.models import CodeGraphConfig

        raw = (config_base or {}).get("code_graph")
        if not isinstance(raw, dict):
            raw = {}
        defaults = CodeGraphConfig()
        return CodeGraphConfig(
            cache_dir=self._resolve_code_graph_cache_dir(raw.get("cache_dir")),
            max_files=parse_int(raw.get("max_files"), defaults.max_files),
            max_source_bytes=parse_source_volume_to_bytes(raw.get("max_source_bytes"), defaults.max_source_bytes),
            max_build_rss_mb=parse_int(raw.get("max_build_rss_mb"), defaults.max_build_rss_mb),
            max_cache_size_mb=parse_int(raw.get("max_cache_size_mb"),
                                       defaults.max_cache_size_mb if defaults.max_cache_size_mb is not None else 2048),
        )

    def _build_code_graph_profile_rail(self, config_base: dict[str, Any]) -> Any:
        # Keep agent_os's optional retrieval_interface argument handling.
        import inspect

        from openjiuwen.harness.rails.code_graph_profile_rail import (
            CodeGraphProfileRail,
        )

        flags = self._code_graph_flags(config_base)
        kwargs = {"config": self._build_code_graph_config(config_base)}
        if "retrieval_interface" in inspect.signature(CodeGraphProfileRail.__init__).parameters:
            kwargs["retrieval_interface"] = flags.retrieval_interface
        return CodeGraphProfileRail(flags.profile, **kwargs)

    def _code_agent_graph_kwargs(self, config_base: dict[str, Any]) -> dict[str, Any]:
        """Port agent_os's code_agent build kwargs; personal calls stay unchanged."""
        flags = self._code_graph_flags(config_base)
        if not flags.on_code_agent:
            return {}
        import inspect

        from openjiuwen.harness.subagents.code_agent import create_code_agent

        kwargs = {"code_graph_profile": flags.profile,
                  "code_graph_config": self._build_code_graph_config(config_base)}
        if "code_graph_retrieval_interface" in inspect.signature(create_code_agent).parameters:
            kwargs["code_graph_retrieval_interface"] = flags.retrieval_interface
        return kwargs

    async def _sync_code_graph(self, config_base: dict[str, Any], *, workspace: str | None = None) -> None:
        """Apply the original rail after develop's tool/skill reload, then warm it."""
        flags = self._code_graph_flags(config_base)
        if not flags.enabled:
            if self._code_graph_warmup_task is not None:
                self._code_graph_warmup_task.cancel()
                self._code_graph_warmup_task = None
            self._code_graph_settings = None
            if self._code_graph_profile_rail is None:
                return
        from openjiuwen.core.retrieval.code_graph.manager import get_code_graph_manager
        from openjiuwen.harness.rails.code_graph_profile_rail import (
            CodeGraphProfileRail,
        )

        root = workspace or getattr(self, "_runtime_workspace_dir", None) or self._project_dir or self._workspace_dir
        settings = (flags, root, deepcopy(config_base.get("code_graph")))
        changed = settings != self._code_graph_settings
        cfg = self._build_code_graph_config(config_base)
        self._instance.deep_config.code_graph_config = cfg
        if self._instance.is_initialized is not True:
            await self._instance.ensure_initialized()
        for old in list(self._instance.find_rails_by_type((CodeGraphProfileRail,))):
            await self._instance.unregister_rail(old)
        rail = self._code_graph_profile_rail
        if changed or rail is None:
            rail = self._build_code_graph_profile_rail(config_base) if flags.on_root else CodeGraphProfileRail("off")
        remove_pending = getattr(self._instance, "remove_pending_rail", None)
        if callable(remove_pending):
            remove_pending(rail)
        await self._instance.register_rail(rail)
        self._code_graph_profile_rail = rail if flags.on_root else None
        self._code_graph_settings = settings
        stats = get_code_graph_manager(cfg).stats(str(root or ""), config=cfg)
        if flags.on_root and (stats.get("limit_exceeded") or stats.get("state") in {"limit_exceeded", "unavailable"}):
            rail.abandon_graph(self._instance, reason=str(stats.get("message") or "unavailable"))
        if changed:
            if self._code_graph_warmup_task is not None:
                self._code_graph_warmup_task.cancel()
            if flags.enabled and root:
                self._code_graph_warmup_task = asyncio.create_task(self._warm_code_graph(str(root), cfg))

    async def _warm_code_graph(self, root: str, cfg: Any) -> None:
        # agent_os's background ensure_fresh, using its grammar preload helper.
        from openjiuwen.core.retrieval.code_graph.manager import get_code_graph_manager

        from jiuwenswarm.server.runtime.agent_adapter.code_graph_setup import (
            preload_code_graph_grammars,
        )

        try:
            if not await asyncio.to_thread(preload_code_graph_grammars):
                raise RuntimeError("Code Graph grammars unavailable")
            await get_code_graph_manager(cfg).ensure_fresh(root, cfg)
        except Exception as exc:
            logger.warning("[CodeGraph] warmup failed: %s", exc)
            rail = self._code_graph_profile_rail
            if rail is not None:
                rail.abandon_graph(self._instance, reason=str(exc))

    def _build_filesystem_rail(self) -> SysOperationRail | None:
        """构建 SysOperationRail（FileSystemRail）."""
        try:
            fs_rail = SysOperationRail()
            logger.info("[JiuwenSwarmCodeAdapter] SysOperationRail create success")
            return fs_rail
        except Exception as exc:
            logger.warning("[JiuwenSwarmCodeAdapter] SysOperationRail create failed: %s", exc)
            return None

    def _build_plan_pre_permission_rail(self):
        from jiuwenswarm.agents.harness.code.rails.code_agent_mode_rail import (
            CodePlanPrePermissionGuardRail,
        )
        return CodePlanPrePermissionGuardRail(self._code_agent_mode_rail)

    def _build_agent_mode_rail(
        self,
        config_base: dict[str, Any] | None = None,
        *,
        compact: bool = False,
    ) -> AgentModeRail | None:
        """构建 CodeAgentModeRail。

        与 Claude Code 对齐：
        - ``plan_mode_attachment_note``: 通过 prompt attachment 注入 plan 提示，
          不修改 system prompt，保持 KV-cache 稳定，
          告知 LLM 必须先调 ``enter_plan_mode``。
        - ``enter_plan_instructions``: 追加到 ``enter_plan_mode`` 的 tool_result，
          包含完整的 5-phase 工作流说明（指令在对话中，不在 system prompt）。
        - ``exit_plan_notification``: 追加到 ``exit_plan_mode`` 的 tool_result，
          显式告知 LLM 已退出 plan 模式，可以开始编辑文件。
        """
        try:
            from jiuwenswarm.agents.harness.code.rails.code_agent_mode_rail import (
                CodeAgentModeRail,
            )

            rail = CodeAgentModeRail(
                allowed_tools=_CODE_PLAN_ALLOWED_TOOLS,
                plan_mode_attachment_note=_PLAN_MODE_SYSTEM_NOTE,
                enter_plan_instructions=_code_enter_plan_instructions(config_base),
                exit_plan_notification=_EXIT_PLAN_MODE_NOTIFICATION,
            )
            if compact:
                graph_profile = self._code_graph_flags(config_base).root_prompt_profile
                rail.set_normal_prompt_sections(
                    lambda language: build_code_normal_sections(code_graph_profile=graph_profile),
                )
            return rail
        except Exception as exc:
            logger.warning("[JiuwenSwarmCodeAdapter] CodeAgentModeRail create failed: %s", exc)
            return None

    @staticmethod
    def _build_code_task_planning_rail() -> CodeTaskPlanningRail | None:
        """Register todo tools without openjiuwen todo system prompt injection."""
        try:
            return CodeTaskPlanningRail()
        except Exception as exc:
            logger.warning("[JiuwenSwarmCodeAdapter] CodeTaskPlanningRail create failed: %s", exc)
            return None

    def _build_structured_ask_user_rail(self) -> StructuredAskUserRail | None:
        """构建 StructuredAskUserRail."""
        try:
            return StructuredAskUserRail(language=self._resolve_runtime_language())
        except Exception as exc:
            logger.warning("[JiuwenSwarmCodeAdapter] StructuredAskUserRail create failed: %s", exc)
            return None

    def _build_confirm_interrupt_rail(self, tool_names: list[str] | None = None) -> Any | None:
        """构建 CodeConfirmInterruptRail（控制类工具需用户确认，含可读提示）."""
        try:
            from jiuwenswarm.agents.harness.code.rails.code_confirm_interrupt_rail import (
                CodeConfirmInterruptRail,
            )

            # exit_plan_mode 由 PlanApprovalInterruptRail 负责计划审批，不再走 ConfirmInterrupt。
            filtered = [name for name in (tool_names or []) if name != "exit_plan_mode"]
            return CodeConfirmInterruptRail(tool_names=filtered or ["switch_mode"])
        except Exception as exc:
            logger.warning("[JiuwenSwarmCodeAdapter] CodeConfirmInterruptRail create failed: %s", exc)
            return None

    def _build_lsp_rail_via_config(self) -> Any:
        """构建 LspRail（带 project_dir 参数）."""
        logger.debug(
            "[JiuwenSwarmCodeAdapter] Building LspRail with project_dir=%s",
            self._project_dir,
        )
        return self._build_lsp_rail(workspace_dir=self._project_dir)

    def _build_lsp_rail(self, workspace_dir: str | None = None) -> LspRail | None:
        """Build LspRail（code 模式专属）."""
        try:
            lsp_rail = LspRail(InitializeOptions(cwd=workspace_dir))
            logger.debug("[JiuwenSwarmCodeAdapter] LspRail create success")
        except ImportError as exc:
            logger.warning("[JiuwenSwarmCodeAdapter] LspRail create failed: [config_error] %s", exc)
            lsp_rail = None
        except FileNotFoundError as exc:
            logger.warning("[JiuwenSwarmCodeAdapter] LspRail create failed: [server_start_failed] %s", exc)
            lsp_rail = None
        except OSError as exc:
            logger.warning("[JiuwenSwarmCodeAdapter] LspRail create failed: [server_start_failed] %s", exc)
            lsp_rail = None
        except Exception as exc:
            logger.warning("[JiuwenSwarmCodeAdapter] LspRail create failed: [unknown] %s", exc)
            lsp_rail = None
        return lsp_rail

    def _build_ttse_rail(self, config: dict[str, Any]) -> Any | None:
        """Code TTSE is constructed exclusively by the plugin context factory."""
        return None

    def _ttse_bank_root(self) -> Path:
        """Code 的 ``_workspace_dir`` 常为 project_dir；经验库固定落在 agent 数据区。"""
        agent_ws = getattr(self, "_agent_workspace_dir", None)
        return Path(agent_ws) if agent_ws else get_agent_workspace_dir()

    def uses_jiuwen_coding_memory(self) -> bool:
        """Whether single-agent Coding selects the Jiuwen memory provider."""
        return (not getattr(self, "_code_team_member", False)
                and is_jiuwen_builtin_memory(self._active_code_config()))

    def _build_coding_memory_rail(self) -> Any | None:
        """Construct a Coding Rail without mounting it."""
        config_base = self._active_code_config()
        jiuwen = self.uses_jiuwen_coding_memory()
        enabled = is_memory_enabled("code", config_base)
        entry_mode = (getattr(self, "_memory_entry_mode", None)
                      or getattr(self, "_session_instance_mode", None)
                      or getattr(self, "_last_mode", None) or "code")
        if uses_jiuwen_team_memory(config_base, entry_mode):
            enabled = False

        if jiuwen:
            enabled = (enabled and get_memory_mode(config_base) == "local"
                       and is_builtin_memory_allowed(config_base)
                       and not getattr(self, "_eternal_conversation_enabled", False))
        if not enabled:
            self._coding_memory_rail = None
            self._coding_memory_config_fingerprint = None
            self._coding_memory_binding = None
            return None
        project_dir = (getattr(self, "_memory_project_dir", self._project_dir) if jiuwen
                       else self._project_dir or self._workspace_dir)
        sdk = jiuwen and get_jiuwen_builtin_mode(config_base) == "sdk"
        binding = {
            "provider": jiuwen_builtin_config_fingerprint(
                config_base, agent_name=self._agent_name,
            ) if jiuwen else "native",
            "project_dir": project_dir,
            "agent_workspace_dir": self._agent_workspace_dir if not jiuwen or sdk else None,
        }
        fingerprint = self._stable_reload_fingerprint({
            **binding,
            "embed": config_base.get("embed") if not jiuwen or sdk else None,
            "models": config_base.get("models") if sdk else None,
        })
        if (self._coding_memory_rail is not None
                and self._coding_memory_config_fingerprint == fingerprint):
            return self._coding_memory_rail
        try:
            if jiuwen:
                rail = build_jiuwen_memory_rail(
                    config_base, agent_name=self._agent_name, scene="code",
                    shared_document_root=True,
                    project=resolve_coding_memory_project_name(project_dir),
                )
            else:
                rail = create_coding_memory_rail(
                    project_dir=project_dir,
                    agent_workspace_dir=self._agent_workspace_dir, config=config_base,
                )
        except Exception as exc:
            logger.warning("[JiuwenSwarmCodeAdapter] Coding memory unavailable: %s", exc)
            rail = None
        if rail is None:
            if (not jiuwen and self._coding_memory_rail is not None
                    and self._coding_memory_binding == binding):
                logger.warning("[JiuwenSwarmCodeAdapter] Memory rebuild failed; keeping the previous "
                               "rail with the same identity, project and storage binding")
                return self._coding_memory_rail
            logger.warning("[JiuwenSwarmCodeAdapter] Memory build failed; memory disabled for the "
                           "requested binding, without falling back to another binding or provider")
        self._coding_memory_rail = rail
        self._coding_memory_binding = binding if rail is not None else None
        self._coding_memory_config_fingerprint = fingerprint if rail is not None else None
        return rail

    def _build_legacy_coding_memory_rail(self) -> Any | None:
        if getattr(self, "_code_team_member", False):
            return self._build_coding_memory_rail()
        self._coding_memory_rail = None
        self._coding_memory_config_fingerprint = None
        self._coding_memory_binding = None
        return None

    async def _handle_memory_rail_by_config(self, mode: str):
        """Code hot reload must never mount the Work memory rail."""
        self._memory_entry_mode = mode
        await self._reconcile_coding_memory()

    async def _handle_external_memory_rail_by_config(self):
        """External Work memory is outside the Coding memory route."""

    async def _prepare_coding_project_memory(self, config: dict[str, Any] | None = None) -> None:
        binding = self._coding_memory_binding
        if binding is None:
            return
        config = self._active_code_config() if config is None else config
        with self._code_spec_config_scope(config):
            if not self.uses_jiuwen_coding_memory():
                return
        if get_jiuwen_memory_scope(config)["session"]:
            return
        project = resolve_coding_memory_project_name(binding["project_dir"])
        membership = (binding["provider"], project)
        if self._prepared_coding_memory_project == membership:
            return

        from jiuwenswarm.agents.harness.common.memory.team_memory_members import (
            prepare_project_memory,
        )

        if await prepare_project_memory(config, project):
            self._prepared_coding_memory_project = membership

    async def _reconcile_coding_memory(self, config_base: dict[str, Any] | None = None) -> None:
        config_base = self._active_code_config() if config_base is None else config_base
        previous = self._coding_memory_rail
        with self._code_spec_config_scope(config_base):
            candidate = await asyncio.to_thread(self._build_legacy_coding_memory_rail)
        if previous is candidate:
            await self._prepare_coding_project_memory(config_base)
            return
        owners = getattr(previous, "attached_agents", ()) if previous is not None else ()
        if previous is not None:
            await self._instance.unregister_rail(previous)
            close = getattr(previous, "aclose", None)
            if callable(close):
                await close()
        if candidate is not None:
            try:
                await self._prepare_coding_project_memory(config_base)
                await self._instance.register_rail(candidate)
                for agent in owners:
                    if agent is not self._instance:
                        await agent.register_rail(candidate)
            except Exception:
                self._coding_memory_rail = None
                self._coding_memory_binding = None
                self._coding_memory_config_fingerprint = None
                close = getattr(candidate, "aclose", None)
                if callable(close):
                    await close()
                raise
        self._code_spec_rails = [rail for rail in self._code_spec_rails if rail is not previous]
        if candidate is not None and candidate not in self._code_spec_rails:
            self._code_spec_rails.append(candidate)
        # Future code_agent instances must see the same selection as the main agent.
        for spec in getattr(self._instance.deep_config, "subagents", ()) or ():
            if getattr(getattr(spec, "agent_card", None), "name", None) == "code_agent":
                rails = [rail for rail in (spec.rails or [SysOperationRail()]) if rail is not previous]
                if candidate is not None and candidate not in rails:
                    rails.append(candidate)
                spec.rails = rails

    def _build_project_memory_rail(self, *, compact: bool = False) -> ProjectMemoryRail | None:
        """Build ProjectMemoryRail to auto-load JIUWENSWARM.md / CLAUDE.md etc.

        Code 模式专属 — 受 modes.code.memory.enabled 开关控制。
        确保能检索到 /init 命令创建 JIUWENSWARM.md 的目录（当前工作目录）。
        """
        config_base = self._active_code_config()
        entry_mode = (getattr(self, "_memory_entry_mode", None)
                      or getattr(self, "_session_instance_mode", None)
                      or getattr(self, "_last_mode", None) or "code")
        if uses_jiuwen_team_memory(config_base, entry_mode):
            return None
        # 检查 memory 开关
        if not is_memory_enabled("code", config_base):
            logger.debug("[JiuwenSwarmCodeAdapter] ProjectMemoryRail disabled by modes.code.memory.enabled")
            return None

        try:
            workspace = self._project_dir or self._workspace_dir or "./"
            language = self._resolve_runtime_language()
            raw_additional_dirs = self._instance_overrides.get(
                "project_memory_additional_directories",
                self._config_cache.get("project_memory", {}).get("additional_directories"),
            )
            if raw_additional_dirs is None:
                raw_additional_dirs = os.getenv("JIUWENSWARM_ADDITIONAL_DIRECTORIES", "")

            if isinstance(raw_additional_dirs, str):
                additional_dirs = [
                    item.strip()
                    for item in raw_additional_dirs.split(os.pathsep)
                    if item.strip()
                ]
            elif isinstance(raw_additional_dirs, (list, tuple, set)):
                additional_dirs = [
                    str(item).strip()
                    for item in raw_additional_dirs
                    if str(item).strip()
                ]
            else:
                additional_dirs = []

            uses_direct_prompt = getattr(self, "_uses_direct_code_base_prompt", None)
            rail = ProjectMemoryRail(
                workspace=workspace,
                language=language,
                additional_directories=tuple(additional_dirs),
                compact=compact and callable(uses_direct_prompt) and uses_direct_prompt(),
            )
            logger.debug(
                "[JiuwenSwarmCodeAdapter] ProjectMemoryRail create success "
                "(workspace=%s, language=%s, additional_dirs=%d)",
                workspace,
                language,
                len(additional_dirs),
            )
            return rail
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "[JiuwenSwarmCodeAdapter] ProjectMemoryRail create failed: %s", exc,
            )
            return None

    def _build_agent_md_prompt_rail(self) -> Any | None:
        """Build AgentMdPromptRail（agent.md/claude.md → prompt attachment）.

        会话工作目录向上最多三层查找，就近命中；内容经 PromptAttachmentManager
        快照/增量管线注入（首次全量、未变不重发、压缩丢失自动重补）。
        """
        try:
            from jiuwenswarm.agents.harness.code.rails.agent_md_prompt_rail import (
                AgentMdPromptRail,
            )

            rail = AgentMdPromptRail()
            logger.debug("[JiuwenSwarmCodeAdapter] AgentMdPromptRail create success")
            return rail
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "[JiuwenSwarmCodeAdapter] AgentMdPromptRail create failed: %s", exc,
            )
            return None

    def _build_design_rail(self) -> Any | None:
        """构建 DesignRail（SDD 状态机，wave-1：需求分析与设计）.

        条件挂载固定 Rail：受 ``modes.code.sdd.enabled`` 开关控制，关闭
        （默认）返回 None，存量行为零回归（NFR-001）。开启时构造
        DesignRail（内部加载+校验 config.yaml，校验失败抛异常被此处
        try/except 捕获 → 返回 None，BC-005），绝不抛异常以免 agent 创建失败。
        DesignRail 挂载时注册 ``sdd_advance`` 工具（rail-owns-tools 模式，
        仅 code + sdd=true 可见，team/deep 零感知）。
        """
        config_base = self._active_code_config() or {}
        code_cfg = (config_base.get("modes") or {}).get("code") or {}
        sdd_cfg = code_cfg.get("sdd") or {}
        if not sdd_cfg.get("enabled", False):
            logger.debug(
                "[JiuwenSwarmCodeAdapter] DesignRail disabled by modes.code.sdd.enabled"
            )
            return None

        try:
            import jiuwenswarm.agents.harness.code.rails.sdd.design_rail as _dr_pkg
            from jiuwenswarm.agents.harness.code.rails.sdd.design_rail import (
                DesignRail as _DesignRail,
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "[JiuwenSwarmCodeAdapter] DesignRail import failed: %s", exc
            )
            return None

        try:
            rail_pkg_dir = Path(_dr_pkg.__file__).resolve().parent
            rail = _DesignRail(
                rail_pkg_dir=rail_pkg_dir,
                project_dir=self._project_dir or self._workspace_dir,
            )
            logger.debug("[JiuwenSwarmCodeAdapter] DesignRail create success")
            return rail
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "[JiuwenSwarmCodeAdapter] DesignRail create failed (config "
                "validation or construction error): %s",
                exc,
            )
            return None

    def _build_worktree_rail_via_config(self) -> WorktreeRail | None:
        """Build WorktreeRail for code mode.

        Mounts enter_worktree / exit_worktree tools on the main agent so it
        can work in an isolated git worktree. WorktreeManager resolves the
        repo root from the runtime cwd via ``find_canonical_git_root``;
        jiuwenswarm anchors the agent cwd to project_dir through Workspace
        on init, so worktrees land under the user's actual repo. Only
        enabled=True is set; other WorktreeConfig knobs keep library
        defaults until a config schema is introduced. The instance is
        cached because mode switches do not unregister this rail.
        """
        if self._worktree_rail is not None:
            logger.debug("[JiuwenSwarmCodeAdapter] WorktreeRail reuse cached instance")
            return self._worktree_rail
        try:
            rail = WorktreeRail(config=WorktreeConfig(enabled=True))
            self._worktree_rail = rail
            logger.debug(
                "[JiuwenSwarmCodeAdapter] WorktreeRail create success (project_dir=%s)",
                self._project_dir,
            )
            return rail
        except Exception as exc:  # noqa: BLE001
            logger.warning("[JiuwenSwarmCodeAdapter] WorktreeRail create failed: %s", exc)
            return None

    # ─── 配置驱动的 Rail/Tool 构建代理 ──────────

    def _build_skill_rail_via_config(self, *, catalog_attachment: bool = False) -> Any:
        """构建 SkillUseRail（从 config 读取参数）.

        同步挂到 ``_skill_rail``：父类 ``refresh_skill_rails`` 只认该属性，
        否则 reconcile 选中/取消 cli/skill MCP 后 rail 不刷新，会话级 bundled
        skills 隔离失效。
        """
        include_tools = not self._is_acp_tool_profile(self._instance_overrides)
        rail = self._build_skill_rail(
            self._config_cache,
            include_tools=include_tools,
            catalog_attachment=catalog_attachment,
        )
        if rail is not None:
            self._skill_rail = rail
        return rail

    def _build_context_assemble_rail(self) -> Any:
        """构建 ContextEngineeringRail."""
        return ContextAssembleRail()

    def _build_context_processor_rail(self) -> Any:
        """构建 ContextProcessorRail — 复用父类逻辑."""
        from jiuwenswarm.agents.harness.common.rails.runtime_prompt_rail import (
            CODE_CONTEXT_CONTINUATION,
        )
        from jiuwenswarm.server.runtime.agent_adapter.interface_deep import (
            _build_context_processor_rail,
        )

        return _build_context_processor_rail(self._config_cache, continuation=CODE_CONTEXT_CONTINUATION)

    def _build_skill_evolution_rail_via_config(self) -> Any:
        """构建 SkillEvolutionRail."""
        return self._build_skill_evolution_rail(self._active_code_config())

    # ─── Subagent 配置 ──────────────────────────

    def _declare_configured_subagents(
            self,
            model: Model,
            config: dict[str, Any],
            config_base: dict[str, Any] | None = None,
    ) -> tuple[SubagentRoster, bool]:
        """Declare subagents for code mode, including the built-in status-line setup agent.

        Declare builders up front. Only presets retained after ``subagent.dispose``
        and additions from ``subagent.register`` are built.

        explore_agent / plan_agent 固定挂载（Code 模式核心子代理）。
        code_agent / browser_agent / cua_agent 按配置启用。

        每个 spec 都带上主 Agent 的 ``sys_operation``：子 Agent 必须和父 Agent 处在
        同一个文件系统边界里。若留空，``DeepAgent.create_subagent`` 会给子 Agent
        新建一个 ``OperationMode.LOCAL`` 的 SysOperation，并按
        ``spec.restrict_to_work_dir or deep_config.restrict_to_work_dir``（父侧默认
        True）打开 ``restrict_to_sandbox``，于是两个方向同时出错：

        - 本地模式（用户选「完全访问」）下子 Agent 反而被锁死在 workspace 里，
          读父 Agent 能读的项目路径会报 "Access denied: Path ... outside sandbox"；
        - sandbox 模式下子 Agent 却拿到 LOCAL SysOperation，直接落到宿主机上跑，
          绕过了整个沙箱。

        注意 ``create_subagent`` 只有在 ``spec.workspace`` 也非空时才采纳
        ``spec.sys_operation``，这里每个 spec 都显式传了 workspace，条件成立。
        """
        react_cfg = config if isinstance(config, dict) else {}
        subagents_cfg = react_cfg.get("subagents")
        if self._code_graph_flags(config_base).on_code_agent and not isinstance(subagents_cfg, dict):
            subagents_cfg = {}

        resolved_language = self._resolve_runtime_language()
        workspace = self._workspace_dir or "./"
        sys_operation = self._sys_operation
        roster = SubagentRoster()
        browser_enabled = self._browser_runtime_enabled()

        def sync_runtime_environment() -> None:
            self._browser_runtime_settings = None
            self._browser_runtime_security_profile = None
            self._sync_browser_runtime_environment(
                config_base,
                runtime_enabled=browser_enabled,
            )

        roster.add_prelude(sync_runtime_environment)

        statusline_setup_cfg = (
            subagents_cfg.get(STATUSLINE_SETUP_AGENT_TYPE)
            if isinstance(subagents_cfg, dict)
            else None
        )
        if self._is_subagent_default_enabled(statusline_setup_cfg):
            statusline_setup_options = (
                statusline_setup_cfg if isinstance(statusline_setup_cfg, dict) else {}
            )

            def build_statusline_setup(parent_model: Model) -> Any:
                return build_statusline_setup_agent_config(
                    parent_model,
                    workspace=workspace,
                    sys_operation=sys_operation,
                    language=resolved_language,
                    max_iterations=parse_int(
                        statusline_setup_options.get("max_iterations"),
                        DEFAULT_STATUSLINE_SETUP_MAX_ITERATIONS,
                    ),
                )

            roster.add(STATUSLINE_SETUP_AGENT_TYPE, build_statusline_setup)

        # ── explore_agent（Code 模式核心子代理，默认启用，可显式关闭）──
        explore_agent_cfg = subagents_cfg.get("explore_agent") if isinstance(subagents_cfg, dict) else None
        if self._is_subagent_default_enabled(explore_agent_cfg) and not roster.has("explore_agent"):

            def build_explore_agent(parent_model: Model) -> Any:
                explore_spec = build_explore_agent_config(
                    model=parent_model,
                    workspace=workspace,
                    sys_operation=sys_operation,
                    language=resolved_language,
                    max_iterations=parse_int(
                        explore_agent_cfg.get("max_iterations") if isinstance(explore_agent_cfg, dict) else None,
                        parse_int(react_cfg.get("max_iterations"), 1000),
                    ),
                )
                explore_spec.factory_kwargs = {"auto_create_workspace": False}
                return explore_spec

            roster.add("explore_agent", build_explore_agent)

        # ── plan_agent（Code 模式核心子代理，默认启用，可显式关闭）──
        plan_agent_cfg = subagents_cfg.get("plan_agent") if isinstance(subagents_cfg, dict) else None
        if self._is_subagent_default_enabled(plan_agent_cfg) and not roster.has("plan_agent"):

            def build_plan_agent(parent_model: Model) -> Any:
                plan_spec = build_plan_agent_config(
                    model=parent_model,
                    workspace=workspace,
                    sys_operation=sys_operation,
                    language=resolved_language,
                    max_iterations=parse_int(
                        plan_agent_cfg.get("max_iterations") if isinstance(plan_agent_cfg, dict) else None,
                        parse_int(react_cfg.get("max_iterations"), 1000),
                    ),
                )
                plan_spec.factory_kwargs = {"auto_create_workspace": False}
                return plan_spec

            roster.add("plan_agent", build_plan_agent)

        if isinstance(subagents_cfg, dict):
            # code_agent subagent — 按配置启用
            code_agent_cfg = subagents_cfg.get("code_agent")
            on_code_agent = self._code_graph_flags(config_base).on_code_agent
            if self._is_subagent_enabled(code_agent_cfg) or on_code_agent:
                if not isinstance(code_agent_cfg, dict):
                    code_agent_cfg = {}

                def build_code_agent(parent_model: Model) -> Any:
                    code_agent_rails = None
                    # 复用主 Agent 已构建的 CodingMemoryRail
                    coding_memory_rail = self._coding_memory_rail
                    if coding_memory_rail is not None:
                        # SysOperationRail is default rail for code_agent;
                        # passing rails overrides defaults, must include it explicitly
                        code_agent_rails = [SysOperationRail(), coding_memory_rail]
                        if self.uses_jiuwen_coding_memory():
                            guard = self._build_memory_forbidden_rail()
                            if guard is not None:
                                code_agent_rails.append(guard)
                    code_spec = build_code_agent_config(
                        parent_model,
                        workspace=workspace,
                        sys_operation=sys_operation,
                        language=resolved_language,
                        rails=code_agent_rails,
                        max_iterations=parse_int(
                            code_agent_cfg.get("max_iterations"),
                            parse_int(react_cfg.get("max_iterations"), 1000),
                        ),
                        **self._code_agent_graph_kwargs(config_base),
                    )
                    if on_code_agent:
                        code_spec.factory_kwargs["auto_create_workspace"] = False
                    else:
                        code_spec.factory_kwargs = {"auto_create_workspace": False}
                    return code_spec

                roster.add("code_agent", build_code_agent)

            # browser_agent
            browser_agent_cfg = subagents_cfg.get("browser_agent")

            if browser_enabled:

                def build_browser_agent(parent_model: Model) -> Any:
                    if not str(os.getenv("BROWSER_DRIVER") or "").strip():
                        os.environ["BROWSER_DRIVER"] = "managed"
                        logger.info(
                            "[JiuwenSwarmCodeAdapter] browser subagent enabled without BROWSER_DRIVER; "
                            "defaulting to managed mode"
                        )
                    browser_spec = build_browser_agent_config(
                        parent_model,
                        workspace=workspace,
                        sys_operation=sys_operation,
                        language=resolved_language,
                        max_iterations=parse_int(
                            browser_agent_cfg.get("max_iterations") if isinstance(browser_agent_cfg, dict) else None,
                            DEFAULT_BROWSER_AGENT_MAX_ITERATIONS,
                        ),
                        # Feeds the Web subagent panel's tool activity (issue #8637).
                        rails=[SubagentToolActivityRail()],
                    )
                    from jiuwenswarm.common.browser_config import (
                        apply_browser_decision_config,
                    )

                    apply_browser_decision_config(browser_spec, config_base)
                    if self._prepare_session_browser_runtime(browser_spec):
                        browser_spec.factory_kwargs["auto_create_workspace"] = False
                        return browser_spec
                    return None

                roster.add("browser_agent", build_browser_agent)

            # cua_agent (desktop automation via screenshots + real input) — 按配置启用
            cua_agent_cfg = subagents_cfg.get("cua_agent")
            cua_agent_cfg = cua_agent_cfg if isinstance(cua_agent_cfg, dict) else {}
            if is_cua_agent_enabled(cua_agent_cfg) and cua_model_rejects_images(model):
                logger.warning(
                    "[JiuwenSwarmCodeAdapter] cua_agent skipped: the model rejects image input "
                    "and cua_agent sees the screen only through screenshots"
                )
            elif is_cua_agent_enabled(cua_agent_cfg):

                def build_cua_agent(parent_model: Model) -> Any:
                    cua_spec = build_cua_agent_config(
                        parent_model,
                        card=build_cua_agent_card(resolved_language),
                        workspace=workspace,
                        sys_operation=sys_operation,
                        language=resolved_language,
                        max_iterations=parse_int(
                            cua_agent_cfg.get("max_iterations"),
                            DEFAULT_CUA_AGENT_MAX_ITERATIONS,
                        ),
                        rails=[SubagentToolActivityRail()],
                        **resolve_cua_factory_options(cua_agent_cfg),
                    )
                    if cua_spec is not None:
                        cua_spec.factory_kwargs["auto_create_workspace"] = False
                    return cua_spec

                roster.add("cua_agent", build_cua_agent)

        # ── 自定义 agent 不加入 deep_config.subagents ──
        # Code 模式下，自定义 agent 由 CodeAgentRail 的 Agent 工具管理，
        # 不走 SubagentRail 的 subagent_spawn / task_tool 路径。
        # （agent 模式仍由 interface_deep.py 的 _load_custom_subagents 管理）
        return roster, False

    def _finalize_configured_subagents(
            self,
            subagents: list[Any],
            should_add_general_purpose: bool,
    ) -> tuple[list[Any] | None, bool]:
        logger.debug(
            "[JiuwenSwarmCodeAdapter] react.subagents resolved specs=%s",
            [
                {
                    "name": getattr(getattr(spec, "agent_card", None), "name", None),
                    "max_iterations": getattr(spec, "max_iterations", None),
                }
                for spec in subagents
            ],
        )
        return subagents or None, False

    # ─── Rail 生命周期(mode切换) ───────────────────

    def _user_interaction_rail_attribute(self) -> str:
        return "_code_ask_user_rail"

    async def _update_rails_for_mode(self, mode: str, *, config_base: dict[str, Any] | None = None) -> None:
        """Code 模式下的 rail 生命周期管理.

        code.normal / code.plan 等模式：
        - 保留 SubagentRail（主 Agent 通过 subagent_spawn 或 task_tool 派发 explore/plan 子代理）
        - 单人 Code 的项目与记忆轨按配置挂载；Jiuwen Team 入口不挂载
        - 卸载 TaskPlanningRail、SkillEvolutionRail
        """
        config_base = self._active_code_config() if config_base is None else config_base
        # 卸载非 code 专属 rails
        rail_specs = (
            ("_task_planning_rail", "TaskPlanningRail"),
            ("_skill_evolution_rail", "SkillEvolutionRail"),
            ("_evolution_interrupt_rail", "EvolutionInterruptRail"),
        )

        for attr, label in rail_specs:
            rail = getattr(self, attr, None)
            if rail is not None:
                await self._instance.unregister_rail(rail)
                setattr(self, attr, None)
                logger.debug(
                    "[JiuwenSwarmCodeAdapter] %s unregistered for %s mode",
                    label, mode,
                )

        # code 模式保留 SubagentRail；若缺失则补充注册
        if self._subagent_rail is None and not is_eval_mode():
            self._subagent_rail = self._build_subagent_rail(config_base)
            if self._subagent_rail is not None:
                await self._instance.register_rail(self._subagent_rail)
                logger.debug(
                    "[JiuwenSwarmCodeAdapter] SubagentRail (re)registered for %s",
                    mode,
                )

        self._memory_entry_mode = mode
        if is_eval_mode():
            # Evaluation runs keep no project/coding memory on the live agent.
            if self._project_memory_rail is not None:
                await self._instance.unregister_rail(self._project_memory_rail)
                self._project_memory_rail = None
        elif (uses_jiuwen_team_memory(config_base, mode)
              or not is_memory_enabled("code", config_base)):
            if self._project_memory_rail is not None:
                await self._instance.unregister_rail(self._project_memory_rail)
                self._project_memory_rail = None
        elif self._project_memory_rail is None:
            with self._code_spec_config_scope(config_base):
                self._project_memory_rail = self._build_project_memory_rail(compact=(
                    getattr(self, "_session_instance_agent_definition", None) is None
                ))
            if self._project_memory_rail is not None:
                await self._instance.register_rail(self._project_memory_rail)
        if not is_eval_mode():
            await self._reconcile_coding_memory(config_base)

        # Refresh declared plugin tool exposure after a mode switch.
        runtime_manager = getattr(self, "_plugin_runtime_manager", None)
        if runtime_manager is not None and not is_eval_mode():
            runtime_manager.refresh_tool_exposure()

        self._last_mode = mode
        await self._sync_personal_context_rail(mode)

    def _build_code_agent_rail(self) -> CodeAgentRail | None:
        """构建 CodeAgentRail，管理 /agents 创建的自定义 agent。"""
        try:
            rail = CodeAgentRail(workspace_dir=self._workspace_dir)
            logger.debug("[JiuwenSwarmCodeAdapter] CodeAgentRail created")
            return rail
        except Exception as exc:  # noqa: BLE001 - degrade to no rail, never fail assembly
            logger.warning("[JiuwenSwarmCodeAdapter] CodeAgentRail create failed: %s", exc)
            return None

    def _build_plan_approval_rail(self) -> PlanApprovalInterruptRail | None:
        """构建 PlanApprovalInterruptRail，管理 plan 审批生命周期。

        ``exit_plan_mode`` 触发即时审批弹窗（对齐 Claude Code），
        用户批准后立即恢复 normal 模式。
        """
        try:
            rail = PlanApprovalInterruptRail()
            logger.debug("[JiuwenSwarmCodeAdapter] PlanApprovalInterruptRail created")
            return rail
        except Exception as exc:  # noqa: BLE001 - degrade to no rail, never fail assembly
            logger.warning("[JiuwenSwarmCodeAdapter] PlanApprovalInterruptRail create failed: %s", exc)
            return None

    def _get_current_agent_rails(
        self, config: dict[str, Any], config_base: dict[str, Any] | None = None
    ) -> list[Any]:
        """扩展父类方法，将 Code/Plan 专属 Rail 纳入热重载范围。

        父类 _get_current_agent_rails 只返回 skill/context/memory 等 rail，
        CodeAgentRail 和 PlanApprovalInterruptRail 不在其中。覆盖此方法确保 config reload
        时这些 rail 被正确重新初始化。
        """
        rails_list = super()._get_current_agent_rails(config, config_base)
        if self._code_agent_rail is not None:
            rails_list.append(self._code_agent_rail)
        if self._code_plan_approval_rail is not None:
            rails_list.append(self._code_plan_approval_rail)
        return rails_list

    # ─── Runtime config ──────────────────────────

    async def _prepare_speculative_rails(
        self, session_id: str, mode: str, project_dir: str | None,
    ) -> None:
        await super()._prepare_speculative_rails(session_id, mode, project_dir)
        if not project_dir:
            return

        async def preload(rail: Any) -> None:
            try:
                await run_history_io(rail.preload_project, project_dir)
            except (OSError, ValueError):
                logger.debug("Optional project Rail prewarm failed: session_id=%s", session_id, exc_info=True)

        # Only independent file discovery overlaps. SDK init, tool publication
        # and plugin transitions retain their original priority order.
        async with asyncio.TaskGroup() as group:
            for rail in (self._agent_md_prompt_rail, self._project_memory_rail):
                if rail is not None:
                    group.create_task(preload(rail))
        if not is_eval_mode():
            try:
                await self._sync_code_graph(self._active_code_config(), workspace=project_dir)
            except Exception:
                logger.debug("Optional Code Graph prewarm failed: session_id=%s", session_id, exc_info=True)

    async def _update_runtime_config(self, runtime_config: JiuWenSwarmDeepAdapter._RuntimeConfig) -> None:
        """Code 模式 runtime config: ProjectMemoryRail 语言同步 + rail 模式切换."""
        if self._instance is None:
            raise RuntimeError("JiuwenSwarmCodeAdapter 未初始化，请先调用 create_instance()")

        config_base = self._active_code_config()
        if self._enable_auto_permission:
            runtime_paths = resolve_bound_runtime_workspace_paths(
                self._require_permission_workspace_binding(),
                project_dir=runtime_config.project_dir,
                workspace_dir=runtime_config.workspace,
                cwd=runtime_config.cwd,
            )
        else:
            runtime_paths = await run_history_io(
                resolve_runtime_workspace_paths,
                internal_workspace_dir=self._agent_workspace_dir,
                project_dir=runtime_config.project_dir or self._project_dir,
                workspace_dir=runtime_config.workspace,
                cwd=runtime_config.cwd,
                session_id=runtime_config.session_id,
                task_name=runtime_config.task_name,
                bind_request=True,
            )
        project_workspace = str(runtime_paths.runtime_workspace_root)
        task_cwd = str(runtime_paths.cwd)
        self._runtime_workspace_dir = project_workspace
        self._session_workspace_snapshot = runtime_paths
        deep_config = getattr(self._instance, "deep_config", None)
        if deep_config is not None:
            # Keep DeepAgentConfig.workspace on the Agent's internal data
            # directory, while shell/file operations start in the request's
            # project or automatically allocated projectless task workspace.
            deep_config.cwd = task_cwd
            deep_config.project_root = str(runtime_paths.project_root)
        self._seed_runtime_cwd(task_cwd, workspace=project_workspace)
        self._bind_jiuwen_memory_project_dir(runtime_config.project_dir or self._project_dir)
        resolved_language = self._resolve_runtime_language()
        resolved_channel = str(runtime_config.channel_id or
                               self._resolve_prompt_channel(runtime_config.session_id) or "web").strip() or "web"
        a4p_config_base = self._a4p_runtime_config()
        with self._code_spec_config_scope(config_base):
            output_language = self._resolve_output_language()
        self._sync_a4p_tools_for_runtime(
            a4p_config_base,
            resolved_channel,
            runtime_config.session_id,
            request_id=runtime_config.request_id,
        )
        if self._runtime_prompt_rail:
            from jiuwenswarm.agents.harness.common.a4p.runtime import (
                is_a4p_preauthorization_active,
            )

            execution_context = AUTHORIZATION_EXECUTION_CONTEXTS.get(
                runtime_config.session_id
            )
            # Language section (response language) must follow the user's
            # preferred language, not the code-mode "en" which only governs
            # system-prompt scaffolding (time/runtime/env sections).
            self._runtime_prompt_rail.set_language(output_language)
            self._runtime_prompt_rail.set_force_english(self._force_english_runtime_prompt)
            self._runtime_prompt_rail.set_channel(resolved_channel)
            self._runtime_prompt_rail.set_a4p_authorizer_available(
                bool(
                    execution_context is not None
                    and execution_context.is_interactive_web
                )
            )
            self._runtime_prompt_rail.set_a4p_preauthorization_active(
                is_a4p_preauthorization_active(a4p_config_base)
            )
            self._runtime_prompt_rail.set_request_metadata(runtime_config.request_metadata)
            self._runtime_prompt_rail.set_model_name(self._resolve_model_name())
            self._runtime_prompt_rail.set_mode(runtime_config.mode)
            self._runtime_prompt_rail.set_trusted_dirs(runtime_config.trusted_dirs)
            self._runtime_prompt_rail.set_runtime_paths(
                cwd=task_cwd,
                project_dir=runtime_config.project_dir or self._project_dir,
                workspace_dir=self._agent_workspace_dir,
                task_workspace_root=(
                    project_workspace if runtime_paths.is_projectless else None
                ),
                task_work_dir=(
                    str(runtime_paths.work_dir)
                    if runtime_paths.work_dir is not None
                    else None
                ),
                task_outputs_dir=(
                    str(runtime_paths.outputs_dir)
                    if runtime_paths.outputs_dir is not None
                    else None
                ),
            )
            self._runtime_prompt_rail.set_execution_paths(
                cwd=task_cwd,
                project_root=str(runtime_paths.project_root),
                workspace=project_workspace,
            )
            self._runtime_prompt_rail.set_session_id(runtime_config.session_id)
            # BrowserTaskPromptRail 已改为 load-aware（按 deep_config.subagents 里是否挂载
            # browser_agent 决定是否追加浏览器策略），不再需要按请求注入 channel。
        agent_md_prompt_rail = getattr(self, "_agent_md_prompt_rail", None)
        if agent_md_prompt_rail is not None:
            agent_md_prompt_rail.set_runtime_paths(cwd=task_cwd)
        eternal_conversation_rail = getattr(self, "_eternal_conversation_rail", None)
        if eternal_conversation_rail is not None:
            self._eternal_conversation_enabled = runtime_config.eternal_conversation_enabled
            eternal_conversation_rail.configure_runtime(
                enabled=runtime_config.eternal_conversation_enabled,
                session_id=runtime_config.session_id,
                request_id=runtime_config.request_id,
                mode=runtime_config.mode,
                channel=resolved_channel,
                project_dir=runtime_config.project_dir or self._project_dir,
                model=getattr(self, "_active_request_model", None) or self._model,
                interaction_resume=runtime_config.interaction_resume,
            )
            if self._eternal_conversation_enabled and self._context_processor_rail is not None:
                self.shutdown_context_session_memory(self._context_processor_rail)
        # PermissionInterruptRail: session 任务目录是 workspace；project_dir 并入 trusted_dirs。
        # 用 getattr 兼容绕过 __init__ 的测试构造（_permission_rail 仅在 rail 构建流程赋值）。
        permission_rail = getattr(self, "_permission_rail", None)
        if permission_rail is not None:
            try:
                apply_permission_trusted_dirs(
                    permission_rail,
                    trusted_dirs=runtime_config.trusted_dirs,
                    project_dir=runtime_config.project_dir or self._project_dir,
                )
            except Exception:
                logger.debug(
                    "[JiuwenSwarmCodeAdapter] permission_rail.set_trusted_dirs failed",
                    exc_info=True,
                )
        # The runtime prompt reads Git state only after rail and tool setup.
        # Overlap its I/O with those updates, preserving their order and
        # joining the write on failure or cancellation as well as success.
        state_write = asyncio.create_task(
            self._publish_runtime_state(
                mode=runtime_config.mode,
                language=output_language,
                channel=resolved_channel,
                session_id=runtime_config.session_id,
                project_dir=runtime_config.project_dir
                or project_workspace
                or self._project_dir
                or self._workspace_dir,
            ),
            name=f"code-runtime-state-{runtime_config.session_id}",
        )
        try:
            # ProjectMemoryRail 语言同步 + trusted_dirs 注入
            if self._project_memory_rail is not None:
                self._project_memory_rail.set_workspace_path(project_workspace)
                self._project_memory_rail.set_language(resolved_language)
                # trusted_dirs 来自 CLI 端的 trusted_dirs / workspace-dir，
                # 包含用户项目目录（即 /init 写 JIUWENSWARM.md 的目录）
                if runtime_config.trusted_dirs and runtime_config.channel_id != "web":
                    self._project_memory_rail.set_additional_directories(
                        runtime_config.trusted_dirs,
                    )

            code_agent_rail = getattr(self, "_code_agent_rail", None)
            if code_agent_rail is not None:
                code_agent_rail.set_workspace_dir(project_workspace)

            self._memory_project_dir = runtime_config.project_dir or self._project_dir
            # code 模式始终走 _update_rails_for_mode 的 code 逻辑
            await self._update_rails_for_mode(runtime_config.mode, config_base=config_base)
            if self._project_memory_rail is not None:
                self._project_memory_rail.set_workspace_path(project_workspace)
            await self._set_user_interaction_enabled(runtime_config.supports_user_interaction)
            await self._update_tools_for_mode(runtime_config.mode, runtime_config.session_id, runtime_config.request_id)
            await self._update_session_tools(
                runtime_config.session_id,
                runtime_config.request_id,
                channel_id=runtime_config.channel_id,
                config_base=config_base,
            )
        finally:
            await state_write
        self._refresh_acp_runtime_tools(
            runtime_config.session_id,
            runtime_config.request_id,
            runtime_config.channel_id,
            runtime_config.request_metadata,
        )
        self._update_prompt_for_mode(runtime_config.mode, resolved_language)
        if is_eval_mode():
            return
        await self._sync_code_graph(self._active_code_config())
        if self._is_session_scoped_adapter:
            await self._attach_tool_revert(runtime_config.session_id, project_workspace)

        # user_todos channel_id per-request sync
        try:
            from jiuwenswarm.agents.harness.common.tools.user_todo_tool import (
                get_decorated_tools as _get_user_todo_tools,
            )
            from jiuwenswarm.agents.harness.common.tools.user_todo_tool import (
                set_global_channel_id as _set_user_todo_channel_id,
            )
            from jiuwenswarm.agents.harness.common.tools.user_todo_tool import (
                set_global_workspace_dir as _set_user_todo_workspace,
            )
            _set_user_todo_workspace(self._agent_workspace_dir)
            _set_user_todo_channel_id(_CRON_TOOL_CHANNEL_ID.get())
            for tool in _get_user_todo_tools():
                self._register_shared_tool(tool)
                self._instance.ability_manager.add(tool.card)
        except ImportError:
            pass

    # ─── Tools 构建 ──────────────────────────

    async def _get_tool_cards(self, agent_id: str) -> list[Any]:
        await self._prepare_skill_retrieval_toolkit(self._active_code_config())
        return self.build_code_tool_cards(agent_id)

    def build_code_tool_cards(self, agent_id: str) -> list[Any]:
        """Build Code tools, including switch-controlled retrieval and multimodal tools.

        ``modes.code.tools`` is an open extension point, so ownership is read
        off each card rather than guessed from the build func: a card that does
        not declare itself shared is treated as agent-owned, which is the safe
        default (a shared instance registered per agent costs an extra object;
        an agent-owned instance registered as shared would pin the first
        session's state for the whole process).

        Args:
            agent_id: Owner id this adapter registers its own instances under.

        Returns:
            The cards of successfully registered tools.
        """
        tool_cards = []

        config_base = self._active_code_config()
        mode_config = config_base.get("modes", {}).get("code", {})
        configured_tools = mode_config.get("tools") or []

        for tool_name in configured_tools:
            if tool_name in MULTIMODAL_TOOL_NAMES or tool_name == code_agent_spec.CODE_SKILL_RETRIEVAL_TOOLKIT:
                continue
            result = self._get_tool_build_func(tool_name, agent_id)
            if result is None:
                logger.warning(
                    "[JiuwenSwarmCodeAdapter] Unknown or failed tool: %s, skipped",
                    tool_name,
                )
                continue
            if isinstance(result, list):
                for tool_instance in result:
                    register_tool(tool_instance, agent_id)
                    tool_cards.append(tool_instance.card)
            else:
                register_tool(result, agent_id)
                tool_cards.append(result.card)
            logger.debug(
                "[JiuwenSwarmCodeAdapter] Tool %s registered from config",
                tool_name,
            )

        with self._code_spec_config_scope(config_base):
            for tool in self._build_skill_retrieval_toolkit(agent_id) or []:
                register_tool(tool, agent_id)
                tool_cards.append(tool.card)

        multimodal_tools = self._register_multimodal_tools(agent_id)
        self._set_multimodal_runtime_state(multimodal_tools)
        tool_cards.extend(tool.card for tool in multimodal_tools)

        return tool_cards

    def _get_tool_build_func(self, tool_name: str, agent_id: str) -> Any | None:
        """根据 tool 名字调用对应构建方法."""
        if tool_name in MULTIMODAL_TOOL_NAMES:
            for group in self._build_multimodal_tool_groups(agent_id).values():
                for tool in group:
                    if tool.card.name == tool_name:
                        return tool
            return None
        method_name = _TOOL_BUILD_NAMES.get(tool_name)
        if method_name is None:
            logger.warning(
                "[JiuwenSwarmCodeAdapter] Unknown tool name in config: %s, skipping",
                tool_name,
            )
            return None
        method = getattr(self, method_name, None)
        if method is None:
            return None
        return method(agent_id)

    def _build_web_free_search_tool(self, agent_id: str) -> Any:
        """构建 web_free_search 工具."""
        return TrustedWebFreeSearchTool(
            language=self._resolve_runtime_language(), agent_id=agent_id
        )

    def _build_web_fetch_webpage_tool(self, agent_id: str) -> Any:
        """构建 web_fetch_webpage 工具."""
        return WebFetchWebpageTool(
            language=self._resolve_runtime_language(), agent_id=agent_id
        )

    def _build_paid_search_tool(self, agent_id: str) -> WebPaidSearchTool | None:
        """条件注册付费搜索工具：有任意一个付费 API Key 才注册."""
        if not is_paid_search_enabled():
            logger.debug("[JiuwenSwarmCodeAdapter] web_paid_search skipped: no paid search API key")
            return None
        tool = WebPaidSearchTool(
            language=self._resolve_runtime_language(), agent_id=agent_id
        )
        self._paid_search_tool = tool
        self._paid_search_registered = True
        return tool

    def _sync_paid_search_tool_for_runtime(self) -> None:
        """Sync paid search while respecting ``modes.code.tools``."""
        self._invalidate_stale_paid_search_tool()
        configured_tools = (
            self._active_code_config()
            .get("modes", {})
            .get("code", {})
            .get("tools")
            or []
        )
        enabled = "web_paid_search" in configured_tools and is_paid_search_enabled()
        agent_id = self._tool_owner_id()
        tools, self._paid_search_registered = self._sync_tool_group(
            current_tools=(
                [self._paid_search_tool] if self._paid_search_tool else []
            ),
            registered=self._paid_search_registered,
            enabled=enabled,
            create_fn=lambda: [
                WebPaidSearchTool(
                    language=self._resolve_runtime_language(),
                    agent_id=agent_id,
                )
            ],
            warn_label="paid search tool",
        )
        self._paid_search_tool = tools[0] if tools else None

    def _build_user_todos_tool(self, agent_id: str) -> list[Any] | None:
        """注册 user_todos 工具."""
        try:
            from jiuwenswarm.agents.harness.common.tools.user_todo_tool import (
                get_decorated_tools as _get_user_todo_tools,
            )
            from jiuwenswarm.agents.harness.common.tools.user_todo_tool import (
                set_global_channel_id as _set_user_todo_channel_id,
            )
            from jiuwenswarm.agents.harness.common.tools.user_todo_tool import (
                set_global_workspace_dir as _set_user_todo_workspace,
            )
            _set_user_todo_workspace(self._agent_workspace_dir)
            _set_user_todo_channel_id(self._runtime_cron_tool_context.channel_id)
            tools = _get_user_todo_tools()
            return tools
        except ImportError:
            logger.debug("[JiuwenSwarmCodeAdapter] user_todos skipped: module not importable")
            return None

    def _build_skill_toolkit(self, agent_id: str) -> list[Any] | None:
        """构建 SkillToolkit 工具（不注册到 Runner，由 _get_tool_cards 统一注册）.

        Declared shared for the same reason as the deep adapter's path: skill
        install/status is a process-wide conversation, so one toolkit instance
        has to serve every adapter.
        """
        try:
            skill_toolkit = SkillToolkit(manager=self._skill_manager)
            tools = mark_stateless(skill_toolkit.get_tools())
            logger.debug(
                "[JiuwenSwarmCodeAdapter] SkillToolkit built: tools=%s",
                [t.card.name for t in tools],
            )
            return tools
        except Exception as exc:
            logger.warning("[JiuwenSwarmCodeAdapter] skill_toolkit build failed: %s", exc)
            return None

    def _skill_retrieval_config_snapshot(self) -> dict[str, Any]:
        if self._code_spec_config_snapshot is not None:
            return self._code_spec_config_snapshot
        if self._config_base_cache is not None:
            return self._config_base_cache
        return self._active_code_config()

    def _build_a4p_tools(self, agent_id: str) -> list[Any]:
        """Build session-bound A4P authorization tools."""
        from jiuwenswarm.agents.harness.common.tools.a4p_tools import get_tools

        self._a4p_tools = list(get_tools(session_id=self._parent_session_id))
        self._a4p_tools_registered = bool(self._a4p_tools)
        return self._a4p_tools

    def _build_skill_retrieval_toolkit(self, agent_id: str) -> list[Any] | None:
        """构建 SkillRetrievalToolkit 工具（不注册到 Runner，由 _get_tool_cards 统一注册）."""
        try:
            tools = self._create_skill_retrieval_tools()
            if not tools:
                return None
            self._skill_retrieval_tools = tools
            self._skill_retrieval_tools_registered = True
            logger.debug(
                "[JiuwenSwarmCodeAdapter] SkillRetrievalToolkit built: tools=%s",
                [tool.card.name for tool in tools],
            )
            return tools
        except Exception as exc:
            logger.warning("[JiuwenSwarmCodeAdapter] skill_retrieval build failed: %s", exc)
            return None

    def _materialize_tool_retrieval_spec_tools(
        self,
        agent_id: str,
        tools: list[Any],
        config_base: dict[str, Any] | None = None,
    ) -> None:
        """Register tool_search for the code spec bundle, gate-driven.

        NOT list-driven (unlike ``_get_tool_build_func`` dispatch): the
        retrieval layer follows the same top-level switches as agent mode —
        mirror of the deep adapter's ``_get_tool_cards`` tail. Called by
        ``harness/code/spec.py::_build_code_tool_bundle`` (the code-mode card
        path; this adapter's create_instance never calls ``_get_tool_cards``).
        Extends ``tools`` in place so the cards ride the standard spec like
        every configured tool.
        """
        if not self._tool_retrieval_tools_enabled_for_runtime(config_base):
            return
        try:
            cards = [
                tool.card for tool in tools if getattr(tool, "card", None) is not None
            ]
            self._tool_retrieval_tools = self._create_tool_retrieval_tools(cards)
            for tool in self._tool_retrieval_tools:
                register_tool(tool, agent_id)
            tools.extend(self._tool_retrieval_tools)
            self._tool_retrieval_tools_registered = bool(self._tool_retrieval_tools)
            logger.debug(
                "[JiuwenSwarmCodeAdapter] ToolRetrievalToolkit registered: tools=%s",
                [tool.card.name for tool in self._tool_retrieval_tools],
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "[JiuwenSwarmCodeAdapter] tool_retrieval registration failed: %s",
                exc,
            )

    def _build_acp_chat_tool(self, agent_id: str) -> Any | None:
        """Register acp_chat when at least one external ACP profile is configured."""
        acp_cfg = self._active_code_config().get("acp_agents")
        if not isinstance(acp_cfg, dict) or not acp_cfg:
            logger.debug("[JiuwenSwarmCodeAdapter] acp_chat skipped: no acp_agents configured")
            return None
        return acp_chat

    def merge_member_mcp_configs(self, agent: Any, config_base: dict[str, Any]) -> int:
        """Merge enabled code-mode MCP configs into a team member agent."""
        deep_config = getattr(agent, "deep_config", None)
        if deep_config is None:
            return 0

        configured_mcps = list(getattr(deep_config, "mcps", None) or [])
        configured_ids = {
            str(getattr(cfg, "server_id", "") or getattr(cfg, "server_name", "") or "")
            for cfg in configured_mcps
        }
        added = 0
        for entry in self._extract_enabled_mcp_server_entries(config_base):
            cfg = self._build_mcp_server_config(entry)
            if cfg is None:
                logger.warning(
                    "[JiuwenSwarmCodeAdapter] skip invalid member mcp server entry: %s",
                    entry.get("name", "<unknown>"),
                )
                continue
            server_id = str(getattr(cfg, "server_id", "") or getattr(cfg, "server_name", "") or "")
            if not server_id or server_id in configured_ids:
                continue
            configured_mcps.append(cfg)
            configured_ids.add(server_id)
            added += 1
        deep_config.mcps = configured_mcps
        return added

    def configure_team_member_agent(
        self,
        agent: Any,
        *,
        parent_agent: Any | None = None,
        skill_manager: Any | None = None,
        member_name: str | None = None,
        role: str | None = None,
        session_id: str | None = None,
        channel_id: str | None = None,
        project_dir: str | None = None,
        runtime_language: str | None = None,
        force_english_runtime_prompt: bool = True,
    ) -> None:
        """Apply the code runtime profile to a team member DeepAgent."""
        self._code_team_member = True
        if skill_manager is not None and hasattr(self, "set_skill_manager"):
            self.set_skill_manager(skill_manager)

        normalized_runtime_language = str(runtime_language or "").strip().lower()
        self._runtime_language_override = (
            resolve_language("cn" if normalized_runtime_language == "zh" else normalized_runtime_language)
            if normalized_runtime_language
            else None
        )
        self._force_english_runtime_prompt = force_english_runtime_prompt

        config_base = get_config()
        self._refresh_multimodal_configs(config_base)
        react_config = (config_base.get("react") or {}).copy()
        self._config_cache = react_config.copy()
        self._instance = agent

        card = getattr(agent, "card", None)
        agent_id = str(getattr(card, "id", "") or member_name or "team_member")
        self._agent_name = str(getattr(card, "name", "") or member_name or role or "team_member")

        parent_project_dir = (
            project_dir
            or str(getattr(parent_agent, "_jiuwenswarm_code_project_dir", "") or "")
            or _resolve_member_workspace_root(parent_agent)
        )
        member_workspace_root = _resolve_member_workspace_root(agent)
        self._project_dir = parent_project_dir or member_workspace_root or react_config.get("project_dir")
        self._workspace_dir = (
            self._project_dir
            or member_workspace_root
            or react_config.get("workspace_dir")
            or str(get_agent_workspace_dir())
        )
        # Coding memory is application data; keep it out of member/project cwd.
        self._agent_workspace_dir = str(get_agent_workspace_dir())
        self._instance_overrides = {
            "agent_name": self._agent_name,
            "project_dir": self._project_dir,
            "channel_id": channel_id,
        }
        initial_workspace = self._project_dir or self._workspace_dir
        self._seed_runtime_cwd(initial_workspace, workspace=initial_workspace)

        model = self._create_model(config_base)
        deep_config = getattr(agent, "deep_config", None)
        if deep_config is not None and getattr(deep_config, "model", None) is None:
            deep_config.model = model
        if deep_config is not None:
            # Keep ``self._sys_operation`` in sync with the member agent's config:
            # _build_configured_subagents() below hands it to every subagent spec so
            # the subagents stay inside the member's filesystem boundary.
            inherited_sys_operation = getattr(deep_config, "sys_operation", None)
            if inherited_sys_operation is None:
                inherited_sys_operation = self._create_sys_operation()
                deep_config.sys_operation = inherited_sys_operation
            self._sys_operation = inherited_sys_operation
        tool_cards = self.build_code_tool_cards(agent_id)
        added_tools = _merge_tool_cards(agent, tool_cards)

        rail_mode = (
            "ptc"
            if getattr(self, "_session_instance_mode", None) == "ptc"
            else "code"
        )
        rails = self._build_agent_rails(react_config, config_base, mode=rail_mode)
        # AgentSSAS backend 初始化 Task 收口(团队子代理路径): 本方法为同步契约
        # 无法 await。backend 按(事件循环, ssas 配置指纹)进程级复用, 仅首次装配
        # 派发初始化 Task; 在途初始化由 rail 的 report_event 入口 _ensure_initialized
        # 兜底(等待而非丢弃), 窗口期不会丢失安全事件, 已初始化 backend 无窗口期。
        added_rails = sum(1 for rail in rails if _queue_rail_if_missing(agent, rail))

        subagents, _should_add_general = self._build_configured_subagents(model, react_config, config_base)
        added_subagents = _merge_subagents(agent, subagents)
        added_mcps = self.merge_member_mcp_configs(agent, config_base)
        if getattr(deep_config, "subagents", None):
            subagent_rail = self._build_subagent_rail(config_base)
            if _queue_rail_if_missing(agent, subagent_rail):
                added_rails += 1

        setattr(agent, "_jiuwenswarm_adapter_mode", "code")
        setattr(agent, "_jiuwenswarm_code_project_dir", self._project_dir or self._workspace_dir)
        setattr(agent, "_jiuwenswarm_project_dir", self._project_dir or self._workspace_dir)
        setattr(agent, "_jiuwenswarm_code_team_member", True)

        logger.info(
            "[JiuwenSwarmCodeAdapter] configured team member as code profile: "
            "member=%s role=%s session=%s channel=%s tools=%d rails=%d subagents=%d mcps=%d project_dir=%s",
            member_name,
            role,
            session_id,
            channel_id,
            added_tools,
            added_rails,
            added_subagents,
            added_mcps,
            self._project_dir,
        )


def _tool_card_identity(card: Any) -> tuple[str, str]:
    return (
        str(getattr(card, "id", "") or ""),
        str(getattr(card, "name", "") or ""),
    )


def _subagent_name(spec: Any) -> str:
    if isinstance(spec, SubAgentConfig):
        return str(getattr(spec.agent_card, "name", "") or "")
    card = getattr(spec, "card", None)
    return str(getattr(card, "name", "") or "")


def _iter_agent_rails(agent: Any) -> list[Any]:
    rails: list[Any] = []
    for attr_name in ("_pending_rails", "_registered_rails"):
        value = getattr(agent, attr_name, None)
        if isinstance(value, list):
            rails.extend(value)
    return rails


def _agent_has_rail_type(agent: Any, rail: Any) -> bool:
    return any(isinstance(existing, type(rail)) for existing in _iter_agent_rails(agent))


def _queue_rail_if_missing(agent: Any, rail: Any) -> bool:
    add_rail = getattr(agent, "add_rail", None)
    if rail is None or not callable(add_rail) or _agent_has_rail_type(agent, rail):
        return False
    add_rail(rail)
    return True


def _merge_tool_cards(agent: Any, tool_cards: list[Any]) -> int:
    ability_manager = getattr(agent, "ability_manager", None)
    add_ability = getattr(ability_manager, "add", None)
    list_abilities = getattr(ability_manager, "list", None)

    existing_keys: set[tuple[str, str]] = set()
    if callable(list_abilities):
        existing_keys = {
            _tool_card_identity(card)
            for card in (list_abilities() or [])
        }

    added = 0
    for card in tool_cards:
        key = _tool_card_identity(card)
        if key in existing_keys:
            continue
        if callable(add_ability):
            add_ability(card)
        existing_keys.add(key)
        added += 1

    deep_config = getattr(agent, "deep_config", None)
    if deep_config is not None:
        configured_tools = list(getattr(deep_config, "tools", None) or [])
        configured_keys = {_tool_card_identity(card) for card in configured_tools}
        for card in tool_cards:
            key = _tool_card_identity(card)
            if key not in configured_keys:
                configured_tools.append(card)
                configured_keys.add(key)
        deep_config.tools = configured_tools
    return added


def _merge_subagents(agent: Any, subagents: list[Any] | None) -> int:
    if not subagents:
        return 0

    deep_config = getattr(agent, "deep_config", None)
    if deep_config is None:
        return 0

    configured_subagents = list(getattr(deep_config, "subagents", None) or [])
    configured_names = {_subagent_name(spec) for spec in configured_subagents}
    added = 0
    for spec in subagents:
        name = _subagent_name(spec)
        if not name or name in configured_names:
            continue
        configured_subagents.append(spec)
        configured_names.add(name)
        added += 1
    deep_config.subagents = configured_subagents
    return added


def _resolve_member_workspace_root(agent: Any) -> str | None:
    deep_config = getattr(agent, "deep_config", None)
    workspace = getattr(deep_config, "workspace", None)
    root_path = getattr(workspace, "root_path", None)
    if root_path:
        return str(root_path)
    return None


def configure_code_team_member_agent(
    agent: Any,
    *,
    parent_agent: Any | None = None,
    skill_manager: Any | None = None,
    member_name: str | None = None,
    role: str | None = None,
    session_id: str | None = None,
    channel_id: str | None = None,
    project_dir: str | None = None,
    runtime_language: str | None = None,
    force_english_runtime_prompt: bool = True,
) -> None:
    """Apply JiuwenSwarmCodeAdapter's runtime profile to a team member DeepAgent."""

    adapter = JiuwenSwarmCodeAdapter()
    adapter.configure_team_member_agent(
        agent,
        parent_agent=parent_agent,
        skill_manager=skill_manager,
        member_name=member_name,
        role=role,
        session_id=session_id,
        channel_id=channel_id,
        project_dir=project_dir,
        runtime_language=runtime_language,
        force_english_runtime_prompt=force_english_runtime_prompt,
    )
