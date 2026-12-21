# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""JiuWenSwarm Code Adapter — code 模式配置驱动适配器.

继承 JiuWenSwarmDeepAdapter，重写 create_instance() 和 rails/tools 注册方法。
从 config.yaml::modes.code.rails/tools 读取配置列表，
通过名字映射查找构建方法来注册。
统一使用 create_deep_agent()，不再使用 create_code_agent()。

Code 模式独占逻辑全部收敛于此：
- LspRail、ProjectMemoryRail、CodingMemoryRail 等 code 专属 rail
- code_agent / explore_agent subagent 配置
- code 模式下 rail 生命周期（保留 SubagentRail、补充 ProjectMemoryRail 等）
"""

from __future__ import annotations

import asyncio
import logging
import os
from typing import Any

from openjiuwen.core.foundation.llm import Model
from openjiuwen.core.foundation.store.base_embedding import EmbeddingConfig
from openjiuwen.core.single_agent import AgentCard
from openjiuwen.harness.factory import create_deep_agent
from openjiuwen.harness.prompts import resolve_language
from openjiuwen.harness.rails import (
    AgentModeRail,
    CodingMemoryRail as _BaseCodingMemoryRail,
    SysOperationRail,
    LspRail
)
from openjiuwen.harness.rails.context_engineer.context_assemble_rail import ContextAssembleRail
from openjiuwen.harness.lsp import InitializeOptions
from openjiuwen.harness.schema.config import SubAgentConfig
from openjiuwen.harness.subagents.browser_agent import build_browser_agent_config
from openjiuwen.harness.subagents.code_agent import build_code_agent_config
from openjiuwen.harness.subagents.explore_agent import build_explore_agent_config
from openjiuwen.harness.subagents.plan_agent import build_plan_agent_config
from openjiuwen.harness.tools.worktree import WorktreeConfig, WorktreeRail
from jiuwenswarm.agents.harness.common.browser_defaults import (
    DEFAULT_BROWSER_AGENT_MAX_ITERATIONS,
)
from jiuwenswarm.server.runtime.agent_adapter.statusline_setup_agent import (
    DEFAULT_STATUSLINE_SETUP_MAX_ITERATIONS,
    STATUSLINE_SETUP_AGENT_TYPE,
    build_statusline_setup_agent_config,
)

from jiuwenswarm.edition import is_enterprise
from jiuwenswarm.common.config import get_sandbox_runtime
from jiuwenswarm.server.runtime.agent_adapter.deep.rail_factory import (
    _build_llm_retry_rail,
    _build_remote_skill_read_only_prompt_rail,
)
from jiuwenswarm.server.runtime.agent_adapter.interface_deep import (
    JiuWenSwarmDeepAdapter,
    _AGENT_CARD_ID,
    _CRON_TOOL_CHANNEL_ID,
    _RailBuildInfo,
    _agent_ras_kwargs_from_config,
    _build_multimodal_image_rail,
    _deep_agent_kv_cache_affinity_config,
    _optional_enable_subagent_runtime,
    _resolve_instance_config_base,
    build_progressive_tool_rail_from_config,
    parse_int,
)
from jiuwenswarm.agents.harness.code.prompt.code_prompt_builder import (
    build_code_system_prompt,
)
from jiuwenswarm.agents.harness.code.rails import (
    CodingArtifactPostProcessRail,
    CodeTaskPlanningRail,
    PlanApprovalInterruptRail,
)
from jiuwenswarm.agents.harness.common.rails import (
    OfficeAceUserProfileRail,
    ProjectMemoryRail,
    StructuredAskUserRail,
)
from jiuwenswarm.agents.harness.common.memory.config import is_memory_enabled
from jiuwenswarm.agents.harness.common.rails.progressive_tool_rail import ProgressiveToolRail
from jiuwenswarm.agents.harness.common.memory.external_memory_config import (
    get_office_ace_user_profile_config,
)
from jiuwenswarm.agents.harness.common.rails.office_ace_user_profile import (
    UserProfileConfig,
)
from jiuwenswarm.agents.harness.common.tools import (
    SkillToolkit,
)
from jiuwenswarm.agents.harness.common.tools.acp_chat import acp_chat
from jiuwenswarm.agents.harness.common.tools.harness_named_web_tools import (
    JiuwenHarnessFetchWebpageTool,
    JiuwenHarnessWebSearchTool,
)
from jiuwenswarm.common.config import get_config
from jiuwenswarm.common.task_loop_config import resolve_task_loop_completion_timeout
from jiuwenswarm.common.tool_ownership import mark_stateless, register_tool
from jiuwenswarm.common.coding_memory_paths import (
    prepare_project_coding_memory_dir,
    resolve_project_coding_memory_dir,
)
from jiuwenswarm.server.runtime.agent_adapter.code_agent_rail import CodeAgentRail
from jiuwenswarm.common.utils import (
    get_agent_workspace_dir,
    get_default_project_session_workspace_dir,
)
from jiuwenswarm.common.runtime_workspace import resolve_runtime_workspace_paths

logger = logging.getLogger(__name__)


class CodingMemoryRail(_BaseCodingMemoryRail):
    """Keep Coding Memory cold-start indexing out of the request path."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._manager_init_task: asyncio.Task[None] | None = None

    async def before_invoke(self, ctx: Any) -> None:
        """Start manager initialization without delaying the user request."""
        if not self._manager_initialized and self._manager_init_task is None:
            self._manager_init_task = asyncio.create_task(
                self._initialize_manager_in_background(ctx),
                name="coding-memory-init",
            )

        self._recalled_content = None
        self._prefetch_task = None

        is_read_only = self._is_read_only(ctx.inputs)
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
        finally:
            if not cancelled and self._manager_init_task is asyncio.current_task():
                self._manager_initialized = True

    @staticmethod
    def _is_read_only(inputs: Any) -> bool:
        """Support callback inputs and lightweight test doubles."""
        values = []
        for name in ("is_cron", "is_heartbeat"):
            value = getattr(inputs, name, False)
            values.append(value() if callable(value) else value)
        return any(values)

    def uninit(self, agent: Any) -> None:
        """Cancel pending initialization before the rail is torn down."""
        task = self._manager_init_task
        self._manager_init_task = None
        if task is not None and not task.done():
            task.cancel()
        super().uninit(agent)


def _parse_config_bool(value: Any, *, default: bool = False) -> bool:
    """Parse YAML and environment-backed boolean config values."""
    if value is None:
        return default
    if isinstance(value, bool):
        return value

    normalized = str(value).strip().lower()
    if normalized in {"1", "true", "yes", "on"}:
        return True
    if normalized in {"0", "false", "no", "off", ""}:
        return False
    return default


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
- Do NOT use todo_create, sessions_list, or other session management tools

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


# Code prompts refer to these tools directly. Keep their schemas available
# without requiring discovery, including after the shared config reload path.
_CODE_EAGER_TOOLS = (
    "lsp",
    "coding_memory_read",
    "coding_memory_write",
    "coding_memory_edit",
    "switch_mode",
    "enter_plan_mode",
    "exit_plan_mode",
)


def _normalize_code_sub_mode(sub_mode: str | None) -> str:
    """Keep creation and reload profile checks identical, including defaults."""
    return str(sub_mode or "normal").strip().lower() or "normal"


# 名字 → 构建方法映射（rail/tool 名字与类方法名对照）
_RAIL_BUILD_NAMES: dict[str, str] = {
    "SysOperationRail": "_build_filesystem_rail",
    "FileSystemRail": "_build_filesystem_rail",     # 别名映射
    "SkillUseRail": "_build_skill_rail_via_config",
    "HeartbeatRail": "_build_heartbeat_rail",
    "AvatarPromptRail": "_build_avatar_rail",
    "TaskPlanningRail": "_build_task_planning_rail",
    "SubagentRail": "_build_subagent_rail",
    "ContextAssembleRail": "_build_context_assemble_rail",
    "ContextProcessorRail": "_build_context_processor_rail",
    "SkillEvolutionRail": "_build_skill_evolution_rail_via_config",
    "ProjectMemoryRail": "_build_project_memory_rail",
    "OfficeAceUserProfileRail": "_build_office_ace_user_profile_rail",
    "CodingMemoryRail": "_build_coding_memory_rail",
    "WorktreeRail": "_build_worktree_rail_via_config",
    "CodeAgentRail": "_build_code_agent_rail",
    "PlanApprovalInterruptRail": "_build_plan_approval_rail",
}

_TOOL_BUILD_NAMES: dict[str, str] = {
    "web_search": "_build_web_search_tool",
    "web_fetch_webpage": "_build_web_fetch_webpage_tool",
    "user_todos": "_build_user_todos_tool",
    "skill_toolkit": "_build_skill_toolkit",
    "skill_retrieval": "_build_skill_retrieval_toolkit",
    "acp_chat": "_build_acp_chat_tool",
}


def _build_coding_memory_directory_node(
    coding_memory_path: str,
    *,
    description: str,
) -> dict[str, Any]:
    return {
        "name": "coding_memory",
        "description": description,
        "path": coding_memory_path,
        "children": [
            {
                "name": "MEMORY.md",
                "description": "Coding 记忆索引",
                "path": "MEMORY.md",
                "children": [],
                "is_file": True,
                "default_content": "",
            },
        ],
    }


def _set_workspace_coding_memory_directory(
    workspace: Any,
    *,
    project_dir: str | None,
    agent_workspace_dir: str,
    description: str = "Coding Agent memory",
) -> None:
    set_directory = getattr(workspace, "set_directory", None)
    if not callable(set_directory):
        return

    coding_memory_path = resolve_project_coding_memory_dir(
        agent_workspace_dir=agent_workspace_dir,
        project_dir=project_dir,
    )
    set_directory(
        _build_coding_memory_directory_node(
            coding_memory_path,
            description=description,
        )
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

    migration = prepare_project_coding_memory_dir(
        project_dir=project_dir,
        agent_workspace_dir=agent_workspace_dir,
    )
    coding_memory_dir = migration.target_dir
    if migration.failed or migration.index_truncated:
        logger.warning(
            "[JiuwenSwarmCodeAdapter] Coding Memory legacy migration needs attention; "
            "continuing with the new directory",
            extra={
                "user_visible": "progress",
                "coding_memory_migration": {
                    "target": migration.target_dir,
                    "sources": migration.source_paths,
                    "sources_found": migration.sources_found,
                    "sources_migrated": migration.sources_migrated,
                    "copied": migration.copied,
                    "duplicates": migration.duplicates,
                    "renamed": migration.renamed,
                    "index_truncated": migration.index_truncated,
                },
            },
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

_CODE_PLAN_ALLOWED_TOOLS: list[str] = [
    "enter_plan_mode",
    "exit_plan_mode",
    "ask_user",
    "task_tool",
    "read_file",
    "grep",
    "list_files",
    "glob",
    "bash",
    "write_file",
    "edit_file",
]


class JiuwenSwarmCodeAdapter(JiuWenSwarmDeepAdapter):
    """Code 模式适配器 — 配置驱动注册 rails/tools.

    继承 JiuWenSwarmDeepAdapter，只重写：
    - create_instance(): 统一使用 create_deep_agent()，不传多模态/上下文引擎参数（completion_timeout 从配置读取）
    - _build_agent_rails(): 固定 Rails (含 LspRail/ProjectMemoryRail/CodingMemoryRail) + 从 config.yaml 读取动态 Rails
    - _get_tool_cards(): 从 config.yaml 读取动态 Tools
    - _build_configured_subagents(): 固定 explore_agent/plan_agent + 按配置启用 code_agent/browser_agent
    - _update_rails_for_mode(): code 模式 rail 生命周期
    - _update_runtime_config(): 保留 ProjectMemoryRail 语言同步
    """

    # 固定 Rails 名字集合 — 用于动态 Rails 去重
    _FIXED_RAIL_NAMES = frozenset({
        "RequestSummaryRail",
        "RuntimePromptRail", "ResponsePromptRail",
        "JiuSwarmStreamEventRail", "SecurityRail",
        "LspRail", "ProjectMemoryRail", "OfficeAceUserProfileRail",
        "PermissionInterruptRail",
        "ContextProcessorRail",
        "ContextOverflowRecoveryRail",
        "NotifyingLLMRetryRail",
        "SysOperationRail", "CodingMemoryRail",
        "CodingArtifactPostProcessRail",
        "AgentModeRail", "StructuredAskUserRail", "ConfirmInterruptRail",
        "FileSystemRail",  # 别名
        # 技能链两条（固定装配，见 _build_agent_rails）：列入固定集后，
        # modes.code.rails 误配这两个名字只会被跳过，不会走动态重复注册。
        "SkillCredentialInjectionRail", "SkillActiveStateRail",
    })

    def __init__(
        self,
        workspace_dir: str | None = None,
        agent_id: str | None = None,
        service_id: str | None = None,
    ) -> None:
        super().__init__(
            workspace_dir=workspace_dir,
            agent_id=agent_id,
            service_id=service_id,
        )
        self._constructor_workspace_dir = self._workspace_dir if workspace_dir else None
        # Code 模式专属 rails — 父类不定义这些属性
        self._lsp_rail: LspRail | None = None
        self._project_memory_rail: ProjectMemoryRail | None = None
        self._coding_memory_rail: CodingMemoryRail | None = None
        self._coding_artifact_post_process_rail: CodingArtifactPostProcessRail | None = None
        self._worktree_rail: WorktreeRail | None = None
        # 单点 source-of-truth, 让 sysop_builder 的"主写入根"分支
        # (project_dir vs get_agent_workspace_dir) 落到 code-agent 这一支。
        # 父类默认 False (deep agent → workspace), Code adapter override 成
        # True (code-agent → project_dir). 见
        # ``sysop_builder.build_filesystem_policy`` 中 line 545 附近的分支。
        self._is_code_agent: bool = True
        self._runtime_language_override: str | None = None
        self._force_english_runtime_prompt: bool = True

    # ─── Language override ────────────────────────

    @staticmethod
    def _resolve_prompt_language() -> str:
        """Code mode always uses English for system prompts."""
        return "en"

    def _resolve_runtime_language(self) -> str:
        """Resolve runtime prompt language for code profile rails."""
        return self._runtime_language_override or "en"

    def _resolve_output_language(self) -> str:
        """Resolve user's preferred output language for runtime_state display.

        Distinct from prompt/runtime language (always "en" in code mode).
        Returns the normalized language code ("cn"/"en") based on
        config.yaml preferred_language, so the Language section injected
        by RuntimePromptRail can instruct the LLM to respond in the
        user's chosen language.
        """
        config_base = get_config()
        raw = str(config_base.get("preferred_language", "zh")).strip().lower()
        if raw == "zh":
            raw = "cn"
        return resolve_language(raw)

    # ─── 初始化 ──────────────────────────────

    async def create_instance(
        self,
        config: dict[str, Any] | None = None,
        *,
        mode: str = "code",
        sub_mode: str = None,
        config_base: dict[str, Any] | None = None,
    ) -> None:
        """初始化 DeepAgent 实例（code 模式）.

        统一使用 create_deep_agent()，不传 vision_model_config /
        audio_model_config / context_engine_config。
        单轮任务循环时限由 react.completion_timeout 指定。
        """
        # Propagate create params to per-session child adapters (see
        # JiuWenSwarmDeepAdapter._get_or_create_session_adapter).  The parent
        # deep adapter sets these fields; code mode must do the same or every
        # chat turn spawns a session adapter with project_dir=None → default
        # coding_memory/.
        self._session_instance_config = dict(config or {}) if isinstance(config, dict) else None
        self._session_instance_mode = mode
        # Skill/plugin installs rebuild through the facade with sub_mode=None.
        # Preserve the profile and pass it to this build as well as new sessions.
        if sub_mode is not None:
            self._session_instance_sub_mode = sub_mode
        sub_mode = self._session_instance_sub_mode

        await self.set_checkpoint()

        self._instance_overrides = dict(config or {}) if isinstance(config, dict) else {}
        config_base = _resolve_instance_config_base(config_base)
        config = config_base.get('react', {}).copy()
        completion_timeout = resolve_task_loop_completion_timeout(config)
        self._config_base_cache = config_base.copy()
        self._startup_config_base = config_base.copy()
        self._refresh_multimodal_configs(config_base)
        self._config_cache = config.copy()
        self._agent_name = self._instance_overrides.get(
            "agent_name", config.get("agent_name", "main_agent")
        )
        self._project_dir = self._instance_overrides.get(
            "project_dir", config.get("project_dir")
        )
        # _workspace_dir: 项目上下文路径，用于 Workspace(root_path)、LspTool 等需要项目目录的组件。
        # 优先使用 project_dir（LspTool sandbox 校验需要）。
        self._workspace_dir = (
            self._project_dir
            or config.get("workspace_dir")
            or self._constructor_workspace_dir
            or str(get_agent_workspace_dir())
        )
        # _agent_workspace_dir: agent 数据存储路径，始终指向系统 workspace，
        # 用于 coding_memory、todo文件等不应写入用户项目目录的数据。
        self._agent_workspace_dir = str(get_agent_workspace_dir())

        self._dreaming_mode = "code"

        if self._skip_own_instance_build():
            return

        model = self._create_model(config_base)
        agent_card = AgentCard(name=self._agent_name, id=_AGENT_CARD_ID)

        tool_cards = await self._get_tool_cards(self._tool_owner_id())
        self._tool_cards = tool_cards

        # 权限护栏由 openjiuwen PermissionInterruptRail + ToolPermissionHost 接管；
        # 无需初始化 jiuwenswarm 内置 PermissionEngine（已弃用）。

        rails_list = self._build_agent_rails(
            config,
            config_base,
            mode=mode,
            sub_mode=sub_mode,
        )

        sys_operation = self._create_sys_operation()
        if sys_operation is None:
            raise RuntimeError("sys_operation is not available, maybe task is not running")
        self._sys_operation = sys_operation

        configured_subagents, _should_add_general = self._build_configured_subagents(model, config, config_base)
        configured_subagents = configured_subagents or []

        workspace = self._build_agent_workspace()
        _set_workspace_coding_memory_directory(
            workspace,
            project_dir=self._project_dir,
            agent_workspace_dir=self._agent_workspace_dir,
            description="Coding Agent 记忆模块",
        )

        self._instance = create_deep_agent(
            model=model,
            card=agent_card,
            tool_owner_id=self._tool_owner_id(),
            system_prompt=build_code_system_prompt(),
            tools=tool_cards if tool_cards else [],
            subagents=configured_subagents,
            rails=rails_list if rails_list else [],
            enable_task_loop=config.get("enable_task_loop", True),
            max_iterations=config.get("max_iterations", 15),
            workspace=workspace,
            sys_operation=sys_operation,
            language=self._resolve_runtime_language(),
            enable_read_image_multimodal=self._resolve_enable_read_image_multimodal(config, model),
            kv_cache_affinity_config=_deep_agent_kv_cache_affinity_config(config, model),
            auto_create_workspace=is_enterprise(),
            completion_timeout=completion_timeout,
            **_optional_enable_subagent_runtime(
                self._resolve_enable_subagent_runtime(config_base),
            ),
            **_agent_ras_kwargs_from_config(config_base),
        )
        self._bind_subagent_runtime_config(config_base)

        # Keep ensure_initialized on the main event loop (same as interface_deep).
        # Running it via run_in_executor + asyncio.run in a worker thread poisons
        # process-wide asyncio.Lock objects (they bind to the temporary loop), and
        # later chats fail with "Lock is bound to a different event loop" → empty
        # answers / skill-train acc=0. Prefer correct locks over ESC latency during init.
        await self._instance.ensure_initialized()
        # 修正 .agent_history 写入路径：openjiuwen 文件工具默认将
        # .agent_history 写到 Workspace.root_path（即项目目录），
        # 这里覆写为 agent 系统 workspace，避免污染用户项目目录。
        for rail in getattr(self._instance, '_registered_rails', []):
            for tool in getattr(rail, 'tools', []) or []:
                if hasattr(tool, '_workspace_path'):
                    setattr(tool, '_workspace_path', self._agent_workspace_dir)
        initial_workspace = self._project_dir or str(
            get_default_project_session_workspace_dir()
        )
        self._seed_runtime_cwd(initial_workspace, workspace=initial_workspace)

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

        # code 模式不传: vision_model_config, audio_model_config,
        # context_engine_config（completion_timeout 已从配置读取传入）

        # Cron tools belong to the agent's standing toolset, not to any one
        # request; build them here so the first turn does not pay for it either.
        self._ensure_cron_tools_registered(self._parent_session_id)
        self._registered_mcp_server_ids.clear()
        self._registered_mcp_servers.clear()
        await self._register_mcp_servers_from_config(config_base, tag="code")
        logger.info("[JiuwenSwarmCodeAdapter] 初始化完成: agent_name=%s", self._agent_name)

        await self.load_user_rails()
        self._register_extension_tools()

    # ─── Rails 构建 ──────────────────────────

    def _build_agent_rails(
            self,
            config: dict[str, Any],
            config_base: dict[str, Any],
            *,
            mode: str = "code",
            sub_mode: str | None = None,
    ) -> list[Any]:
        """Build rails for code mode: fixed rails + dynamic rails from config.

        Code 模式固定包含 LspRail、ProjectMemoryRail、CodingMemoryRail。plan 相关
        的 rails 同样固定挂载，不按子模式分叉。技能链的 active_state / credential
        两条 rail 与 agent 模式一致固定挂载（见列表后的 insert(0/1)）。
        """
        mode_config = config_base.get("modes", {}).get("code", {})
        artifact_config = mode_config.get("artifact_post_process") or {}
        coauthor_header_enabled = (
            _parse_config_bool(
                artifact_config.get("coauthor_header"),
            )
            if isinstance(artifact_config, dict)
            else False
        )

        # 固定 Rails — code 模式特有
        rail_infos = [
            _RailBuildInfo("_request_summary_rail", self._build_request_summary_rail),
            _RailBuildInfo("_runtime_prompt_rail", self._build_runtime_prompt_rail),
            _RailBuildInfo("_response_prompt_rail", self._build_response_prompt_rail),
            _RailBuildInfo(
                "_multimodal_image_rail",
                _build_multimodal_image_rail,
                {
                    # 与 DeepAdapter 对齐：请求时回退到 deep_config.enable_read_image_multimodal。
                    "enable_image_multimodal": None,
                    "max_total_bytes": config.get("multimodal_image_budget"),
                    "max_visual_tokens": config.get("multimodal_image_token_budget"),
                    "max_count": config.get("multimodal_image_max_count"),
                },
            ),
            _RailBuildInfo("_skill_retrieval_prompt_rail", self._build_skill_retrieval_prompt_rail),
            # RemoteSkillReadOnlyPromptRail: 提示声明为只读的沙箱技能目录（F_07），
            # 与 deep 侧同款；没有只读的沙箱技能时 rail 空转（零影响）。
            _RailBuildInfo(
                "_remote_skill_read_only_prompt_rail",
                _build_remote_skill_read_only_prompt_rail,
            ),
            _RailBuildInfo("_stream_event_rail", self._build_stream_event_rail),
            _RailBuildInfo(
                "_coding_artifact_post_process_rail",
                self._build_coding_artifact_post_process_rail,
                {"coauthor_header_enabled": coauthor_header_enabled},
            ),
            _RailBuildInfo("_security_rail", self._build_security_rail),
            _RailBuildInfo("_lsp_rail", self._build_lsp_rail_via_config),
            _RailBuildInfo("_project_memory_rail", self._build_project_memory_rail),
            _RailBuildInfo(
                "_office_ace_user_profile_rail",
                self._build_office_ace_user_profile_rail,
            ),
            _RailBuildInfo(
                "_permission_rail",
                self._build_permission_rail_for_agent,
                {
                    "config": config_base,
                    "llm": self._model,
                    "model_name": config_base.get("models", {}).get(
                        "default", {}
                    ).get("model_client_config", {}).get("model_name", "gpt-4"),
                },
            ),
            _RailBuildInfo("_code_filesystem_rail", self._build_filesystem_rail),
            _RailBuildInfo("_coding_memory_rail", self._build_coding_memory_rail),
            _RailBuildInfo("_code_agent_mode_rail", self._build_agent_mode_rail),
            _RailBuildInfo("_code_ask_user_rail", self._build_structured_ask_user_rail),
            _RailBuildInfo(
                "_code_confirm_interrupt_rail",
                self._build_confirm_interrupt_rail,
                {"tool_names": ["switch_mode"]},
            ),
            _RailBuildInfo("_context_processor_rail", self._build_context_processor_rail),
            # 溢出兜底：与链路 A（DeepAdapter）对齐，复用父类 _build_context_overflow_recovery_rail。
            # ContextOverflowRecoveryRail 在 413/上下文溢出时靠 set_force_compact 触发 FullCompact。
            _RailBuildInfo(
                "_context_overflow_recovery_rail",
                self._build_context_overflow_recovery_rail,
            ),
            _RailBuildInfo("_code_task_planning_rail", self._build_code_task_planning_rail),
            _RailBuildInfo("_code_agent_rail", self._build_code_agent_rail),
            _RailBuildInfo("_code_plan_approval_rail", self._build_plan_approval_rail),
            # 与上游 02957a531 对齐：挂到链路末端（context_processor 之后），
            # 保证 ON_USER_MESSAGE 投影替换发生在上下文初始化链路之后。
            _RailBuildInfo(
                "_eternal_conversation_rail", self._build_eternal_conversation_rail
            ),
        ]

        # 技能链两条 rail 必须与 agent 模式（interface_deep._build_agent_rails
        # 的 insert(0/1)）对齐：SkillActiveStateRail 持久化会话级 active_skill，
        # SkillCredentialInjectionRail 按它把 runtime config 的 react.skill_envs
        # 注入 shell 工具。缺任一 = 「技能能激活、脚本却读不到凭据 env」。
        # 不放 config.yaml::modes.code.rails：_RAIL_BUILD_NAMES 没有这两个名字，
        # 配在那里只会被当成 unknown rail 跳过。
        rail_infos.insert(
            0,
            _RailBuildInfo(
                "_skill_credential_injection_rail",
                self._build_skill_credential_injection_rail,
                {"config": config},
            ),
        )
        rail_infos.insert(
            1,
            _RailBuildInfo(
                "_skill_active_state_rail",
                self._build_skill_active_state_rail,
                {"config": config},
            ),
        )
        # SkillSleepRail 有意不挂：code 覆写的 _reconcile_evolution_rails 每次
        # reload 主动停用演进链，休眠训练属演进能力，挂上会被立即停用。

        normalized_sub_mode = _normalize_code_sub_mode(sub_mode)
        # The CodeAdapter may be rebuilt through JiuWenSwarm.create_instance(),
        # whose compatibility default is mode="agent" even when this adapter
        # already owns a Code session.  Sub-mode is the reliable profile key:
        # normal/plan are single-Agent, while Team profiles are assembled by
        # the declarative swarm provider and must not register this rail twice.
        if normalized_sub_mode in {"normal", "plan"}:
            # Append, don't insert at a fixed index, to avoid silent misplacement.
            rail_infos.append(
                _RailBuildInfo(
                    "_a2a_outbound_toolkit_rail",
                    self._build_a2a_outbound_toolkit_rail,
                ),
            )
            # 团队成员由 swarm 装配自己的重试 Rail。
            rail_infos.append(
                _RailBuildInfo(
                    "_llm_retry_rail",
                    _build_llm_retry_rail,
                    {"config_base": config_base},
                ),
            )
            # 模型路由（ModelRoutingRail）只在单 agent code 模式挂载：auto 档
            # （params.enable_routing=True）跑分类器、超阈值才切模型，具体模型名走 skip。
            # code.team / team.plan 由 relay 侧翻成具体 id，故与 team profile 一并排除。
            rail_infos.append(
                _RailBuildInfo(
                    "_model_routing_rail",
                    self._build_model_routing,
                    {"config": config_base},
                ),
            )
        else:
            self._model_routing_rail = None

        # 动态 Rails — 从 config.yaml::modes.code.rails 读取
        # 跳过已在固定列表中的 rail，避免重复注册
        configured_rails = mode_config.get("rails") or []

        for rail_name in configured_rails:
            if rail_name in self._FIXED_RAIL_NAMES:
                logger.info(
                    "[JiuwenSwarmCodeAdapter] Rail %s already in fixed set, skipping dynamic registration",
                    rail_name,
                )
                continue
            method_name = _RAIL_BUILD_NAMES.get(rail_name)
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
            attr_name = f"_dynamic_{rail_name}"
            rail_infos.append(_RailBuildInfo(attr_name, method))
            logger.info(
                "[JiuwenSwarmCodeAdapter] Dynamic rail %s queued from config",
                rail_name,
            )

        # Filter single-agent MCP schemas from the first turn. Team members
        # need their collaboration/workspace tools directly visible; their
        # tool policy belongs to the team assembly path.
        if normalized_sub_mode in {"normal", "plan"}:
            rail_infos.append(
                _RailBuildInfo(
                    "_progressive_tool_rail",
                    self._build_progressive_tool_rail,
                    {"config": config, "sub_mode": normalized_sub_mode},
                )
            )

        # Keep the unified react.disabled_tools policy consistent with agent
        # mode. Its low priority makes it run after fixed and dynamic rails
        # have registered their tools.
        rail_infos.append(
            _RailBuildInfo(
                "_disabled_tools_rail",
                self._build_disabled_tools_rail,
                {"config": config},
            )
        )

        return self._instantiate_rails(rail_infos, config_base)

    def _build_progressive_tool_rail(
        self, config: dict[str, Any], *, sub_mode: str | None = None
    ) -> ProgressiveToolRail | None:
        """Share lazy-loading policy while preserving code's direct tools."""
        # Creation passes its profile explicitly; reload uses the saved one.
        # Returning None also retires a rail mounted by an older version.
        normalized_sub_mode = _normalize_code_sub_mode(
            sub_mode if sub_mode is not None else self._session_instance_sub_mode
        )
        if normalized_sub_mode not in {"normal", "plan"}:
            return None
        # Reuse the common policy factory; emit only the code adapter mount log.
        rail = build_progressive_tool_rail_from_config(
            config,
            language=self._resolve_runtime_language(),
            agent_id=self._tool_owner_id(),
            agent_card_id=self._tool_owner_id(),
            deepresearch_context_provider=self._get_deepresearch_tool_context,
            active_skill_provider=self._get_progressive_active_skill,
        )
        if rail is not None:
            rail.eager_tools = list(dict.fromkeys([*rail.eager_tools, *_CODE_EAGER_TOOLS]))
            logger.info(
                "[JiuwenSwarmCodeAdapter] ProgressiveToolRail mounted mode=%s sub_mode=%s",
                "progressive" if rail.enabled else "skill-gate-only",
                normalized_sub_mode,
            )
        return rail

    # ─── Code 专属 Rail 构建 ────────────────

    def _build_filesystem_rail(self) -> SysOperationRail | None:
        """构建 SysOperationRail（FileSystemRail）."""
        try:
            fs_rail = SysOperationRail(with_code_tool=True)
            logger.info("[JiuwenSwarmCodeAdapter] SysOperationRail create success")
            return fs_rail
        except Exception as exc:
            logger.warning("[JiuwenSwarmCodeAdapter] SysOperationRail create failed: %s", exc)
            return None

    def _build_agent_mode_rail(self) -> AgentModeRail | None:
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

            return CodeAgentModeRail(
                allowed_tools=_CODE_PLAN_ALLOWED_TOOLS,
                plan_mode_attachment_note=_PLAN_MODE_SYSTEM_NOTE,
                enter_plan_instructions=_ENTER_PLAN_MODE_INSTRUCTIONS_EN,
                exit_plan_notification=_EXIT_PLAN_MODE_NOTIFICATION,
            )
        except Exception as exc:
            logger.warning("[JiuwenSwarmCodeAdapter] CodeAgentModeRail create failed: %s", exc)
            return None

    @staticmethod
    def _build_coding_artifact_post_process_rail(
        *, coauthor_header_enabled: bool = False,
    ) -> CodingArtifactPostProcessRail | None:
        """Build code-only artifact post-processing without todo lifecycle hooks."""
        try:
            return CodingArtifactPostProcessRail(
                coauthor_header_enabled=coauthor_header_enabled,
            )
        except Exception as exc:
            logger.warning(
                "[JiuwenSwarmCodeAdapter] CodingArtifactPostProcessRail create failed: %s",
                exc,
            )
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
            return StructuredAskUserRail(
                language=self._resolve_runtime_language(),
                continue_after_skip=True,
            )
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
        logger.info(
            "[JiuwenSwarmCodeAdapter] Building LspRail with project_dir=%s",
            self._project_dir,
        )
        return self._build_lsp_rail(workspace_dir=self._project_dir)

    def _build_lsp_rail(self, workspace_dir: str | None = None) -> LspRail | None:
        """Build LspRail（code 模式专属）."""
        try:
            lsp_rail = LspRail(InitializeOptions(cwd=workspace_dir))
            logger.info("[JiuwenSwarmCodeAdapter] LspRail create success")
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

    def _build_coding_memory_rail(self) -> CodingMemoryRail | None:
        """构建 CodingMemoryRail（主 Agent 和 code_agent subagent 共用）.

        通过 self._coding_memory_rail 缓存避免重复构建。
        受 modes.code.memory.enabled 开关控制，关闭时返回 None。
        """
        # 检查 memory 开关
        if not is_memory_enabled("code", get_config()):
            logger.info("[JiuwenSwarmCodeAdapter] CodingMemoryRail disabled by modes.code.memory.enabled")
            return None

        # 单例保护：如果已构建，直接返回缓存实例
        if self._coding_memory_rail is not None:
            logger.info("[JiuwenSwarmCodeAdapter] CodingMemoryRail reuse cached instance")
            return self._coding_memory_rail

        try:
            coding_memory_rail = create_coding_memory_rail(
                project_dir=self._project_dir,
                agent_workspace_dir=self._agent_workspace_dir,
                config=get_config(),
            )
            # 缓存实例，供 code_agent 复用
            self._coding_memory_rail = coding_memory_rail
            logger.info("[JiuwenSwarmCodeAdapter] CodingMemoryRail create success")
            return coding_memory_rail

        except Exception as exc:
            logger.warning("[JiuwenSwarmCodeAdapter] CodingMemoryRail create failed: %s", exc)
            return None

    def _build_project_memory_rail(self) -> ProjectMemoryRail | None:
        """Build ProjectMemoryRail to auto-load JIUWENSWARM.md / CLAUDE.md etc.

        Code 模式专属 — 受 modes.code.memory.enabled 开关控制。
        确保能检索到 /init 命令创建 JIUWENSWARM.md 的目录（当前工作目录）。
        """
        # 检查 memory 开关
        if not is_memory_enabled("code", get_config()):
            logger.info("[JiuwenSwarmCodeAdapter] ProjectMemoryRail disabled by modes.code.memory.enabled")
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

            rail = ProjectMemoryRail(
                workspace=workspace,
                language=language,
                additional_directories=tuple(additional_dirs),
            )
            logger.info(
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

    @staticmethod
    def _build_office_ace_user_profile_rail() -> OfficeAceUserProfileRail | None:
        """Build OfficeAceUserProfileRail to inject cloud-side user profile.

        启用条件由 external memory 开关 + provider=officeace_cloud + 凭证齐全隐含控制
        （``get_office_ace_user_profile_config`` 综合判定，``cfg["enabled"]`` 为结果）。
        不满足 → rail 不挂载（零残留）。
        """
        try:
            cfg = get_office_ace_user_profile_config(get_config())
            if not cfg["enabled"]:
                logger.info(
                    "[JiuwenSwarmCodeAdapter] OfficeAceUserProfileRail disabled "
                    "(external memory off / provider not officeace_cloud / credentials incomplete)",
                )
                return None
            rail = OfficeAceUserProfileRail(UserProfileConfig(**cfg))
            logger.info(
                "[JiuwenSwarmCodeAdapter] OfficeAceUserProfileRail create success "
                "(user=%s, endpoint=%s)",
                cfg["user_id"],
                cfg["endpoint"],
            )
            return rail
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "[JiuwenSwarmCodeAdapter] OfficeAceUserProfileRail create failed: %s",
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
            logger.info("[JiuwenSwarmCodeAdapter] WorktreeRail reuse cached instance")
            return self._worktree_rail
        try:
            rail = WorktreeRail(config=WorktreeConfig(enabled=True))
            self._worktree_rail = rail
            logger.info(
                "[JiuwenSwarmCodeAdapter] WorktreeRail create success (project_dir=%s)",
                self._project_dir,
            )
            return rail
        except Exception as exc:  # noqa: BLE001
            logger.warning("[JiuwenSwarmCodeAdapter] WorktreeRail create failed: %s", exc)
            return None

    # ─── 配置驱动的 Rail/Tool 构建代理 ──────────

    def _build_skill_rail_via_config(self) -> Any:
        """构建 SkillUseRail（从 config 读取参数）."""
        include_tools = not self._is_acp_tool_profile(self._instance_overrides)
        return self._build_skill_rail(
            self._config_cache,
            include_tools=include_tools,
        )

    def _build_context_assemble_rail(self) -> Any:
        """构建 ContextEngineeringRail."""
        return ContextAssembleRail()

    def _build_context_processor_rail(self) -> Any:
        """构建 ContextProcessorRail — 复用父类逻辑."""
        from jiuwenswarm.server.runtime.agent_adapter.interface_deep import _build_context_processor_rail
        return _build_context_processor_rail(self._config_cache)

    def _build_skill_evolution_rail_via_config(self) -> Any:
        """构建 SkillEvolutionRail."""
        return self._build_skill_evolution_rail(get_config())

    # ─── Subagent 配置 ──────────────────────────

    @staticmethod
    def _subagent_list_has_name(subagents: list, name: str) -> bool:
        """检查 subagents 列表中是否已包含指定名字的 subagent."""
        for spec in subagents:
            if isinstance(spec, SubAgentConfig):
                if spec.agent_card.name == name:
                    return True
            else:
                card = getattr(spec, "card", None)
                if getattr(card, "name", None) == name:
                    return True
        return False

    def _build_configured_subagents(
            self,
            model: Model,
            config: dict[str, Any],
            config_base: dict[str, Any] | None = None,
    ) -> tuple[list[Any] | None, bool]:
        """Build subagents for code mode, including the built-in status-line setup agent.

        explore_agent / plan_agent 固定挂载（Code 模式核心子代理）。
        code_agent / browser_agent 按配置启用。

        每个 spec 都带上父 Agent 的 ``sys_operation``，子 Agent 才能和父 Agent 落在
        同一套文件系统边界上。
        """
        react_cfg = config if isinstance(config, dict) else {}
        subagents_cfg = react_cfg.get("subagents")

        resolved_language = self._resolve_runtime_language()
        workspace = self._workspace_dir or "./"
        sys_operation = self._sys_operation
        subagents: list[Any] = []

        statusline_setup_cfg = (
            subagents_cfg.get(STATUSLINE_SETUP_AGENT_TYPE)
            if isinstance(subagents_cfg, dict)
            else None
        )
        if self._is_subagent_default_enabled(statusline_setup_cfg):
            statusline_setup_options = (
                statusline_setup_cfg if isinstance(statusline_setup_cfg, dict) else {}
            )
            subagents.append(
                build_statusline_setup_agent_config(
                    model,
                    workspace=workspace,
                    sys_operation=sys_operation,
                    language=resolved_language,
                    max_iterations=parse_int(
                        statusline_setup_options.get("max_iterations"),
                        DEFAULT_STATUSLINE_SETUP_MAX_ITERATIONS,
                    ),
                )
            )

        # ── 固定挂载：explore_agent（Code 模式核心子代理，始终启用）──
        if not self._subagent_list_has_name(subagents, "explore_agent"):
            explore_agent_cfg = subagents_cfg.get("explore_agent") if isinstance(subagents_cfg, dict) else None
            explore_spec = build_explore_agent_config(
                model=model,
                workspace=workspace,
                sys_operation=sys_operation,
                language=resolved_language,
                max_iterations=parse_int(
                    explore_agent_cfg.get("max_iterations") if isinstance(explore_agent_cfg, dict) else None,
                    react_cfg.get("max_iterations", 15),
                ),
            )
            explore_spec.factory_kwargs = {"auto_create_workspace": False}
            subagents.append(explore_spec)

        # ── 固定挂载：plan_agent（Code 模式核心子代理，始终启用）──
        if not self._subagent_list_has_name(subagents, "plan_agent"):
            plan_agent_cfg = subagents_cfg.get("plan_agent") if isinstance(subagents_cfg, dict) else None
            plan_spec = build_plan_agent_config(
                model=model,
                workspace=workspace,
                sys_operation=sys_operation,
                language=resolved_language,
                max_iterations=parse_int(
                    plan_agent_cfg.get("max_iterations") if isinstance(plan_agent_cfg, dict) else None,
                    react_cfg.get("max_iterations", 15),
                ),
            )
            plan_spec.factory_kwargs = {"auto_create_workspace": False}
            subagents.append(plan_spec)

        if isinstance(subagents_cfg, dict):
            # code_agent subagent — 按配置启用
            code_agent_cfg = subagents_cfg.get("code_agent")
            if self._is_subagent_enabled(code_agent_cfg):
                code_agent_rails = None
                # 复用主 Agent 已构建的 CodingMemoryRail
                coding_memory_rail = self._coding_memory_rail
                if coding_memory_rail is not None:
                    # SysOperationRail is default rail for code_agent;
                    # passing rails overrides defaults, must include it explicitly
                    code_agent_rails = [SysOperationRail(with_code_tool=True), coding_memory_rail]
                code_spec = build_code_agent_config(
                    model,
                    workspace=workspace,
                    sys_operation=sys_operation,
                    language=resolved_language,
                    rails=code_agent_rails,
                    max_iterations=parse_int(
                        code_agent_cfg.get("max_iterations"),
                        react_cfg.get("max_iterations", 15),
                    ),
                )
                code_spec.factory_kwargs = {"auto_create_workspace": False}
                subagents.append(code_spec)

            # browser_agent
            browser_agent_cfg = subagents_cfg.get("browser_agent")

            browser_enabled = self._browser_runtime_enabled()
            if browser_enabled:
                # Same gate as the deep adapter: do not rewrite driver / CDP
                # env unless this code agent is actually registering browser.
                self._sync_browser_runtime_environment(config_base)
                browser_max_iterations = None
                if isinstance(browser_agent_cfg, dict):
                    browser_max_iterations = browser_agent_cfg.get("max_iterations")
                browser_spec = build_browser_agent_config(
                    model,
                    workspace=workspace,
                    sys_operation=sys_operation,
                    language=resolved_language,
                    max_iterations=parse_int(
                        browser_max_iterations,
                        DEFAULT_BROWSER_AGENT_MAX_ITERATIONS,
                    ),
                )
                browser_spec.factory_kwargs = {"auto_create_workspace": False}
                subagents.append(browser_spec)

        # ── 自定义 agent 不加入 deep_config.subagents ──
        # Code 模式下，自定义 agent 由 CodeAgentRail 的 Agent 工具管理，
        # 不走 SubagentRail 的 task_tool 路径。
        # （agent 模式仍由 interface_deep.py 的 _load_custom_subagents 管理）

        return subagents or None, False

    # ─── Rail 生命周期(mode切换) ───────────────────

    def _user_interaction_rail_attribute(self) -> str:
        return "_code_ask_user_rail"

    async def _update_rails_for_mode(self, mode: str) -> None:
        """Code 模式下的 rail 生命周期管理.

        code.normal / code.plan 等模式：
        - 保留 SubagentRail（主 Agent 通过 task_tool 派发 explore/plan 子代理）
        - 保留 ProjectMemoryRail（code 模式始终挂载）
        - 保留 CodingMemoryRail（code 模式始终挂载）
        - 卸载 TaskPlanningRail、SkillEvolutionRail
        """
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
                logger.info(
                    "[JiuwenSwarmCodeAdapter] %s unregistered for %s mode",
                    label, mode,
                )

        # code 模式保留 SubagentRail；若缺失则补充注册
        if self._subagent_rail is None:
            self._subagent_rail = self._build_subagent_rail()
            if self._subagent_rail is not None:
                await self._instance.register_rail(self._subagent_rail)
                logger.info(
                    "[JiuwenSwarmCodeAdapter] SubagentRail (re)registered for %s",
                    mode,
                )

        # code 模式保留 ProjectMemoryRail；若缺失则补充注册
        if self._project_memory_rail is None:
            self._project_memory_rail = self._build_project_memory_rail()
            if self._project_memory_rail is not None:
                await self._instance.register_rail(self._project_memory_rail)
                logger.info(
                    "[JiuwenSwarmCodeAdapter] ProjectMemoryRail (re)registered for %s",
                    mode,
                )

        # code 模式保留 CodingMemoryRail；若缺失则补充注册
        if self._coding_memory_rail is None:
            coding_memory_rail = self._build_coding_memory_rail()
            if coding_memory_rail is not None:
                # _build_coding_memory_rail 已缓存到 self._coding_memory_rail
                await self._instance.register_rail(coding_memory_rail)
                logger.info(
                    "[JiuwenSwarmCodeAdapter] CodingMemoryRail (re)registered for %s",
                    mode,
                )

        self._last_mode = mode
        await self._sync_personal_context_rail(mode)

    async def _reconcile_evolution_rails(self) -> None:
        """Keep evolution rails disabled for every Code adapter reload."""
        if (
            self._skill_evolution_rail is not None
            or self._evolution_interrupt_rail is not None
        ):
            await self._unconfigure_active_evolution_rails()

    def _build_code_agent_rail(self) -> CodeAgentRail | None:
        """构建 CodeAgentRail，管理 /agents 创建的自定义 agent。"""
        try:
            rail = CodeAgentRail(workspace_dir=self._workspace_dir)
            logger.info("[JiuwenSwarmCodeAdapter] CodeAgentRail created")
            return rail
        except Exception as exc:
            logger.warning("[JiuwenSwarmCodeAdapter] CodeAgentRail create failed: %s", exc)
            return None

    def _build_plan_approval_rail(self) -> PlanApprovalInterruptRail | None:
        """构建 PlanApprovalInterruptRail，管理 plan 审批生命周期。

        ``exit_plan_mode`` 触发即时审批弹窗（对齐 Claude Code），
        用户批准后立即恢复 normal 模式。
        """
        try:
            rail = PlanApprovalInterruptRail()
            logger.info("[JiuwenSwarmCodeAdapter] PlanApprovalInterruptRail created")
            return rail
        except Exception as exc:
            logger.warning("[JiuwenSwarmCodeAdapter] PlanApprovalInterruptRail create failed: %s", exc)
            return None

    def _get_current_agent_rails(
        self, config: dict[str, Any], config_base: dict[str, Any] | None = None
    ) -> tuple[list[Any], list[Any]]:
        """扩展父类方法，将 Code/Plan 专属 Rail 纳入热重载范围。

        父类 _get_current_agent_rails 只返回 skill/context/memory 等 rail，
        CodeAgentRail 和 PlanApprovalInterruptRail 不在其中。覆盖此方法确保 config reload
        时这些 rail 被正确重新初始化。
        """
        if (
            _normalize_code_sub_mode(self._session_instance_sub_mode) not in {"normal", "plan"}
            and "tool_lazy_load" not in config
        ):
            # Partial reloads normally preserve this rail. Code team profiles
            # must still retire historical mis-mounts, without mutating config.
            config = {**config, "tool_lazy_load": {}}
        rails_list, rails_to_unregister = super()._get_current_agent_rails(
            config, config_base
        )
        if self._code_agent_rail is not None:
            rails_list.append(self._code_agent_rail)
        if self._code_plan_approval_rail is not None:
            rails_list.append(self._code_plan_approval_rail)
        return rails_list, rails_to_unregister

    # ─── Runtime config ──────────────────────────

    async def _update_runtime_config(self, runtime_config: "JiuWenSwarmDeepAdapter._RuntimeConfig") -> None:
        from jiuwenswarm.common.path_provider import (
            bind_path_session_id,
            reset_path_session_id,
        )

        token = bind_path_session_id(runtime_config.session_id)
        try:
            await self._update_runtime_config_with_path_context(runtime_config)
        finally:
            reset_path_session_id(token)

    def _refresh_skill_rail_sessions_root(self) -> None:
        """每请求把可信租户 sessions root 刷进技能 rail。

        BUG20261202429073：skill rail 的 sessions root 是构造期快照，而后台
        构造（prewarm/reload）没有租户绑定，root 落到 workspace_dir 推算的
        默认路径。请求的 tenant 绑定活不过 supervisor round task，必须在请求
        阶段刷新：错根会让 after_tool_call 的激活写入在
        ``session_directory(...).is_dir()`` 处按「会话不存在」静默丢弃
        （activated 日志照打），门控 get_session_active_skill 经 context var
        读同一错根恒得 None → SKILL_GATE 拦截死循环（内存视图 source_skill
        正常、落盘恒空）。与 deep 的 _apply_runtime_config_stages 每请求
        刷新对齐；getattr(None 跳过) 兼容 rail 尚未装配的窗口（code 不装配
        _skill_authorization_rail，保持跳过即可）。
        """
        from jiuwenswarm.common.utils import get_agent_sessions_dir

        sessions_root = get_agent_sessions_dir()
        for rail_name in ("_skill_active_state_rail", "_skill_authorization_rail"):
            rail = getattr(self, rail_name, None)
            if rail is not None:
                rail.set_sessions_root(sessions_root)

    async def _update_runtime_config_with_path_context(
        self,
        runtime_config: "JiuWenSwarmDeepAdapter._RuntimeConfig",
    ) -> None:
        """Code 模式 runtime config: ProjectMemoryRail 语言同步 + rail 模式切换."""
        if self._instance is None:
            raise RuntimeError("JiuwenSwarmCodeAdapter 未初始化，请先调用 create_instance()")

        # BUG20261202429073：技能 rail 的构造期 root 快照可能来自无租户绑定的
        # 后台构造，错根使激活写入被静默丢弃、SKILL_GATE 读侧恒 None。与 deep
        # 的 _apply_runtime_config_stages 对齐：每请求先刷新可信租户会话根
        # （详见 _refresh_skill_rail_sessions_root）。
        self._refresh_skill_rail_sessions_root()

        runtime_paths = resolve_runtime_workspace_paths(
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
        if project_workspace != getattr(self, "_sandbox_active_workspace_root", None):
            self._sandbox_active_workspace_root = project_workspace
            if get_sandbox_runtime().get("enabled"):
                await self.apply_sandbox_runtime_patch(
                    get_sandbox_runtime(), files_changed=True
                )
        deep_config = getattr(self._instance, "deep_config", None)
        if deep_config is not None:
            deep_config.cwd = task_cwd
            deep_config.project_root = str(runtime_paths.project_root)
        self._seed_runtime_cwd(task_cwd, workspace=project_workspace)
        # 插件载体：会话工作区变化时重建 sandbox sysop（deep 侧同构调用点，S_04
        # N20 / 评审 #205832477）。code 模式组卡同样拿不到会话工作区（回退
        # agent 根），不重建则 isolation key 停在回退值（projectless 会话共享
        # 同一沙箱）、旧 key 沙箱泄漏到 idle TTL、工具 cwd 落 policy 之外；
        # pre_deploy / local / 未变化时内部幂等跳过，不影响既有路径。
        try:
            await self._sync_sandbox_workspace(project_workspace)
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "[JiuwenSwarmCodeAdapter] sync sandbox workspace failed: %s", exc
            )
        # _seed_runtime_cwd 继承自 deep：远端工作区激活时 CwdState 已切到沙箱
        # 路径并带 remote 标记。重绑通道（轮任务不继承请求任务的 init_cwd）
        # 必须存同一套远端路径与标记，否则轮任务会把宿主路径盖回去、remote
        # 丢失（与 deep 侧同一契约，评审 #205588030）。
        remote_ws = self._remote_sandbox_workspace()
        if self._stream_event_rail is not None:
            self._stream_event_rail.set_runtime_cwd_paths(
                cwd=remote_ws or task_cwd,
                project_root=(
                    remote_ws
                    if remote_ws
                    else (
                        runtime_config.project_dir
                        or self._project_dir
                        or project_workspace
                    )
                ),
                workspace=remote_ws or project_workspace,
                remote=bool(remote_ws),
            )
            # Keep metadata copy for effective_project_dir ContextVar rebind in
            # before_tool_call (code mode also uses StreamEventRail).
            meta = dict(runtime_config.request_metadata or {})
            meta.setdefault("request_id", runtime_config.request_id or "")
            meta.setdefault("channel_id", runtime_config.channel_id or "")
            meta.setdefault("session_id", runtime_config.session_id)
            md_epd = (
                meta.get("effective_project_dir")
                if isinstance(meta.get("effective_project_dir"), str)
                else None
            )
            meta["effective_project_dir"] = (
                md_epd.strip() if md_epd and md_epd.strip() else project_workspace
            )
            self._stream_event_rail.set_skill_turbo_request_metadata(meta)
        resolved_language = self._resolve_runtime_language()
        resolved_channel = str(runtime_config.channel_id or
                               self._resolve_prompt_channel(runtime_config.session_id) or "web").strip() or "web"
        if self._runtime_prompt_rail:
            self._runtime_prompt_rail.set_session_id(runtime_config.session_id)
            # Language section (response language) must follow the user's
            # preferred language, not the code-mode "en" which only governs
            # system-prompt scaffolding (time/runtime/env sections).
            self._runtime_prompt_rail.set_language(self._resolve_output_language())
            self._runtime_prompt_rail.set_force_english(self._force_english_runtime_prompt)
            self._runtime_prompt_rail.set_channel(resolved_channel)
            self._runtime_prompt_rail.set_model_name(self._resolve_model_name())
            self._runtime_prompt_rail.set_mode(runtime_config.mode)
            self._runtime_prompt_rail.set_trusted_dirs(runtime_config.trusted_dirs)
            self._runtime_prompt_rail.set_runtime_paths(
                cwd=task_cwd,
                project_dir=runtime_config.project_dir or self._project_dir,
                # Agent data root (skills/memory/todo), not project context.
                workspace_dir=self._agent_workspace_dir,
                task_workspace_root=project_workspace if runtime_paths.is_projectless else None,
                task_work_dir=str(runtime_paths.work_dir) if runtime_paths.work_dir else None,
                task_outputs_dir=str(runtime_paths.outputs_dir) if runtime_paths.outputs_dir else None,
            )
            self._runtime_prompt_rail.set_execution_paths(
                cwd=remote_ws or task_cwd,
                project_root=(
                    # 远端模式下同为远端路径，理由同 StreamEventRail 侧。
                    remote_ws if remote_ws else str(runtime_paths.project_root)
                ),
                workspace=remote_ws or project_workspace,
                remote=bool(remote_ws),
            )
            self._runtime_prompt_rail.set_request_system_prompt(
                runtime_config.request_system_prompt
            )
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
        # PermissionInterruptRail: per-request trusted_dirs 注入，使 external_directory
        # 检查将这些子树视为 internal 而跳过 ask/deny（与 RuntimePromptRail 对齐）。
        # 用 getattr 兼容绕过 __init__ 的测试构造（_permission_rail 仅在 rail 构建流程赋值）。
        permission_rail = getattr(self, "_permission_rail", None)
        if permission_rail is not None:
            try:
                trusted_dirs = list(runtime_config.trusted_dirs or ())
                if runtime_paths.is_projectless:
                    trusted_dirs.append(project_workspace)
                permission_rail.set_trusted_dirs(trusted_dirs)
            except Exception:
                logger.debug(
                    "[JiuwenSwarmCodeAdapter] permission_rail.set_trusted_dirs failed",
                    exc_info=True,
                )
        # Offload git/YAML runtime_state persistence so code/flash per-request
        # paths do not stall the Worker event loop (/health), same as deep stream.
        self._schedule_runtime_state_write(
            mode=runtime_config.mode,
            language=self._resolve_output_language(),
            channel=resolved_channel,
            session_id=runtime_config.session_id,
            project_dir=runtime_config.project_dir
            or task_cwd
            or self._project_dir
            or self._workspace_dir,
        )

        # ProjectMemoryRail 语言同步 + trusted_dirs 注入
        if self._project_memory_rail is not None:
            self._project_memory_rail.set_language(resolved_language)
            self._project_memory_rail.set_workspace_path(project_workspace)
            # trusted_dirs 来自 CLI 端的 trusted_dirs / workspace-dir，
            # 包含用户项目目录（即 /init 写 JIUWENSWARM.md 的目录）
            if runtime_config.trusted_dirs:
                self._project_memory_rail.set_additional_directories(
                    runtime_config.trusted_dirs,
                )

        code_agent_rail = getattr(self, "_code_agent_rail", None)
        if code_agent_rail is not None:
            code_agent_rail.set_workspace_dir(project_workspace)

        # code 模式始终走 _update_rails_for_mode 的 code 逻辑
        await self._update_rails_for_mode(runtime_config.mode)
        await self._set_user_interaction_enabled(runtime_config.supports_user_interaction)
        await self._update_tools_for_mode(runtime_config.mode, runtime_config.session_id, runtime_config.request_id)
        await self._update_session_tools(
            runtime_config.session_id,
            runtime_config.request_id,
            channel_id=runtime_config.channel_id,
        )
        self._refresh_acp_runtime_tools(
            runtime_config.session_id,
            runtime_config.request_id,
            runtime_config.channel_id,
            runtime_config.request_metadata,
        )
        self._update_prompt_for_mode(runtime_config.mode, resolved_language)

        # user_todos channel_id per-request sync
        try:
            from jiuwenswarm.agents.harness.common.tools.user_todo_tool import (
                get_decorated_tools as _get_user_todo_tools,
                set_global_workspace_dir as _set_user_todo_workspace,
                set_global_channel_id as _set_user_todo_channel_id,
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
        return self.build_code_tool_cards(agent_id)

    def build_code_tool_cards(self, agent_id: str) -> list[Any]:
        """Get tool cards for code mode — from config.yaml::modes.code.tools.

        ``modes.code.tools`` is an open extension point, so ownership is read
        off each card rather than guessed from the build func: a card that does
        not declare itself shared is treated as agent-owned, which is the safe
        default (a shared instance registered per agent costs an extra object;
        an agent-owned instance registered as shared would pin the first
        session's state for the whole process).

        Args:
            agent_id: Owner id this adapter registers its own instances under.

        Returns:
            The cards of every successfully registered configured tool.
        """
        tool_cards = []

        config_base = get_config()
        mode_config = config_base.get("modes", {}).get("code", {})
        configured_tools = mode_config.get("tools") or []

        for tool_name in configured_tools:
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
            logger.info(
                "[JiuwenSwarmCodeAdapter] Tool %s registered from config",
                tool_name,
            )

        return tool_cards

    def _get_tool_build_func(self, tool_name: str, agent_id: str) -> Any | None:
        """根据 tool 名字调用对应构建方法."""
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

    def _build_web_search_tool(self, agent_id: str) -> Any:
        """Build unified ``web_search`` tool."""
        return JiuwenHarnessWebSearchTool(
            language=self._resolve_runtime_language(), agent_id=agent_id
        )

    def _build_web_fetch_webpage_tool(self, agent_id: str) -> Any:
        """构建 web_fetch_webpage 工具."""
        return JiuwenHarnessFetchWebpageTool(
            language=self._resolve_runtime_language(), agent_id=agent_id
        )

    def _build_user_todos_tool(self, agent_id: str) -> list[Any] | None:
        """注册 user_todos 工具."""
        try:
            from jiuwenswarm.agents.harness.common.tools.user_todo_tool import (
                get_decorated_tools as _get_user_todo_tools,
                set_global_workspace_dir as _set_user_todo_workspace,
                set_global_channel_id as _set_user_todo_channel_id,
            )
            _set_user_todo_workspace(self._agent_workspace_dir)
            _set_user_todo_channel_id(self._runtime_cron_tool_context.channel_id)
            tools = _get_user_todo_tools()
            return tools
        except ImportError:
            logger.info("[JiuwenSwarmCodeAdapter] user_todos skipped: module not importable")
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
            logger.info(
                "[JiuwenSwarmCodeAdapter] SkillToolkit built: tools=%s",
                [t.card.name for t in tools],
            )
            return tools
        except Exception as exc:
            logger.warning("[JiuwenSwarmCodeAdapter] skill_toolkit build failed: %s", exc)
            return None

    def _skill_retrieval_tools_enabled_for_runtime(
        self,
        config_base: dict[str, Any] | None = None,
    ) -> bool:
        """Respect code-mode configured tools during runtime skill retrieval sync."""
        if not super()._skill_retrieval_tools_enabled_for_runtime(config_base):
            return False
        config = config_base if isinstance(config_base, dict) else get_config()
        configured_tools = config.get("modes", {}).get("code", {}).get("tools") or []
        return "skill_retrieval" in configured_tools

    def _build_skill_retrieval_toolkit(self, agent_id: str) -> list[Any] | None:
        """构建 SkillRetrievalToolkit 工具（不注册到 Runner，由 _get_tool_cards 统一注册）."""
        if not self._skill_retrieval_tools_enabled_for_runtime():
            logger.info("[JiuwenSwarmCodeAdapter] SkillRetrievalToolkit skipped: disabled")
            return None
        try:
            tools = self._create_skill_retrieval_tools()
            if not tools:
                return None
            self._skill_retrieval_tools = tools
            self._skill_retrieval_tools_registered = bool(tools)
            logger.info(
                "[JiuwenSwarmCodeAdapter] SkillRetrievalToolkit built: tools=%s",
                [tool.card.name for tool in tools],
            )
            return tools
        except Exception as exc:
            logger.warning("[JiuwenSwarmCodeAdapter] skill_retrieval build failed: %s", exc)
            return None

    def _build_acp_chat_tool(self, agent_id: str) -> Any | None:
        """Register acp_chat when at least one external ACP profile is configured."""
        acp_cfg = get_config().get("acp_agents")
        if not isinstance(acp_cfg, dict) or not acp_cfg:
            logger.info("[JiuwenSwarmCodeAdapter] acp_chat skipped: no acp_agents configured")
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
        self._session_instance_mode = "code"
        self._session_instance_sub_mode = "team"
        if skill_manager is not None and hasattr(self, "set_skill_manager"):
            self.set_skill_manager(skill_manager)

        normalized_runtime_language = str(runtime_language or "").strip().lower()
        if normalized_runtime_language == "zh":
            normalized_runtime_language = "cn"
        self._runtime_language_override = (
            resolve_language(normalized_runtime_language)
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
        inherited_sys_operation = (
            getattr(deep_config, "sys_operation", None) if deep_config is not None else None
        )
        if inherited_sys_operation is None:
            inherited_sys_operation = self._create_sys_operation()
            if deep_config is not None:
                deep_config.sys_operation = inherited_sys_operation
        self._sys_operation = inherited_sys_operation
        tool_cards = self.build_code_tool_cards(agent_id)
        added_tools = _merge_tool_cards(agent, tool_cards)

        _set_coding_memory_directory(
            agent,
            self._project_dir,
            self._agent_workspace_dir,
        )

        rails = self._build_agent_rails(
            react_config,
            config_base,
            mode="code",
            sub_mode="team",
        )
        added_rails = sum(1 for rail in rails if _queue_rail_if_missing(agent, rail))

        subagents, _should_add_general = self._build_configured_subagents(model, react_config, config_base)
        added_subagents = _merge_subagents(agent, subagents)
        added_mcps = self.merge_member_mcp_configs(agent, config_base)
        if getattr(deep_config, "subagents", None):
            subagent_rail = self._build_subagent_rail()
            if _queue_rail_if_missing(agent, subagent_rail):
                added_rails += 1

        setattr(agent, "_jiuwenswarm_adapter_mode", "code")
        setattr(agent, "_jiuwenswarm_code_project_dir", self._project_dir or self._workspace_dir)
        setattr(agent, "_jiuwenswarm_project_dir", self._project_dir or self._workspace_dir)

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


def _set_coding_memory_directory(
    agent: Any,
    project_dir: str | None,
    agent_workspace_dir: str,
) -> None:
    deep_config = getattr(agent, "deep_config", None)
    workspace = getattr(deep_config, "workspace", None)
    _set_workspace_coding_memory_directory(
        workspace,
        project_dir=project_dir,
        agent_workspace_dir=agent_workspace_dir,
        description="Coding Agent memory",
    )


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
