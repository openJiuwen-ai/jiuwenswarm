# Copyright (c) Huawei Technologies Co., Ltd. 2025-2026. All rights reserved.

"""chat.send 参数契约。

本文件定义 chat.send 的参数结构。
"""

from typing import Literal, NotRequired, TypedDict

# ── ``plan_entry_source`` 字面量契约常量 ──
# 这些字面量是前后端共享的硬契约：
# - 后端 ``AgentWebSocketServer._is_explicit_plan_entry_request`` 只认这些字面量
#   （通过 ``_PLAN_ENTRY_SOURCES`` 间接引用本常量）；
# - TUI ``app-state.ts`` ``pendingPlanEntrySource`` 与 Web 前端
#   ``useWebSocket.ts`` ``resolvePlanEntryPayload`` 序列化成 ``plan_entry_source``
#   字段，必须使用同名字面量。
# 改动这些取值前先跑 ``tests/unit_tests/test_plan_entry_source_contract.py``。
PLAN_ENTRY_SOURCE_SLASH_COMMAND = "slash_command"
"""TUI 的 ``/plan`` 命令产出的 entry source。"""

PLAN_ENTRY_SOURCE_PLAN_TOGGLE = "plan_toggle"
"""Web 用户手动打开 Plan 开关的那一条消息产出的 entry source。"""

PLAN_ENTRY_SOURCES: frozenset[str] = frozenset(
    {
        PLAN_ENTRY_SOURCE_SLASH_COMMAND,
        PLAN_ENTRY_SOURCE_PLAN_TOGGLE,
    }
)
"""``plan_entry_source`` 字段的合法取值集合（防重入闸门只认这几种）。"""


class ExecutionSettings(TypedDict, total=False):
    """Team-session environment policy supplied by the host UI on ``chat.send``."""

    independent_git_identity: bool
    environment: dict[str, str | None]


class ChatSendParams(TypedDict, total=False):
    """chat.send 参数契约（TypedDict，供类型标注与文档）。

    说明：
    - content: 用户消息正文（主字段，保留 /skill 等标记原样）
    - query: DEPRECATED. 历史双发字段，将逐步迁移到 content。
            参见 PLAN_chat_send_params_standardization.md §3.3-2。
    - skills: 用户选中的 skill 名列表；单 Agent 作为 prompt 提示，
              普通 Team 同时更新 Team 级 Skill 可见性，专家团不允许额外选择。
    - mode: 运行模式（agent.plan / agent.fast / code.normal / team 等）
    - attachments: 附件列表（@file 等）
    - files: 文件更新字典（传统字段，逐步迁出到 attachments）
    - agent_template_name: 当前会话期望专家名；缺失保持，非空 load/切换，"" 卸载当前专家。
    - agent_group_name: 首次 Team 构建时选择的专家团包；会话建立后不可切换。
    - plugin_names: 当前会话期望插件名全集；缺失保持，list[str] 差量同步，[] 卸载全部插件。
    """

    content: str
    """用户消息正文（主字段）。保留 /skill 等标记原样，不剥离。"""

    group_id: NotRequired[str]
    """Managed group ID; the server resolves the session after checking ownership.

    Group clients can omit session_id. If both IDs are supplied, they must match.
    """

    group_members: list[dict]

    intent: NotRequired[Literal["chat", "task"]]
    """Group input intent. Mentions alone do not create executions."""

    message: NotRequired[str]
    """创建/修改 Skill 等场景的约定字段，与 content 等价。"""

    query: str
    """DEPRECATED: 历史双发字段，当前与 content 同值。

    将逐步废弃，未来统一只用 content。新代码应优先读 content；query 保留为兼容过渡。
    """

    skills: NotRequired[list[str]]
    """用户选中的 skill 名列表（可选）。

    - 来源：TUI/web 前端从 content 提取（如 /doc /review）或 UI 选择器。
    - 单 Agent：作为 prompt 提示（塞入 user_message_context["skills_to_use"]）。
    - 普通 Team（未绑定专家团）：同时作为 Team 级 Skill 选择，写入团队可见性配置，
            Leader 和成员的 Skill rail 都会合成该选择。
    - 普通 Team 中缺失字段：保持已有 Team Skill 选择；显式 ``[]``：
            清除 Team 级显式选择并恢复默认继承全库。
    - 普通 Team 中非空列表：每项必须是已安装、未禁用的 Skill 目录名；
            否则在 Team 运行前返回 ``chat.error``。
    - 本次选择或会话已绑定专家团：非空列表返回 ``chat.error``；
            缺失或 ``[]`` 不修改专家团 Skill 配置，包内声明的 Skill 正常保留。
    - 创建/修改 Skill：固定传 ``["skill-creator"]``（所有 Skill Creator 的统一入口）。
    """

    metadata: NotRequired[dict]
    """请求级元数据。创建/修改 Skill 时含 ``scene``（create_skill|edit_skill）、
    可选 ``target_skill``，以及编辑场景可选 ``target_skill_type``
    （``skill`` / ``swarm_skill`` / ``multimodal_skill``）。
    广场打开已收入 ``workswarm-builtin`` 的子能力时，``scene`` 为
    ``use_builtin_capability``，并带 ``capability``。
    """

    extension_params: NotRequired[dict[str, dict]]
    """Request-local plugin parameters, keyed by package namespace.

    Omitted means an empty map. ``chat.params`` may normalize or reject it
    before native Agent input. These values do not override platform fields.
    """

    mode: NotRequired[str]
    """运行模式。如 agent.plan / agent.fast / code.normal / code.team / team。"""

    ui_language: NotRequired[Literal["zh", "en"]]
    """当前页面界面语言（本请求覆盖）。

    只控制 Web 界面自身的语言（前端 i18n），不参与回复语言、lead-in 或团队文案决议。
    """

    preferred_response_language: NotRequired[Literal["auto", "zh", "en"]]
    """模型最终回复语言。

    省略与 ``auto`` 都不把整段 ``content`` 当成回复语锚，最终回复跟本轮指令。
    ``zh`` / ``en`` 约束最终回复使用该语言。
    已有会话锁时，lead-in 与团队文案保持该锁，不因本字段重检。
    """

    attachments: NotRequired[list[dict]]
    """附件列表（@file 等）。结构待统一定义。"""

    media_items: NotRequired[list[dict]]
    """Media records. Steer accepts only image paths returned by media.persist
    for this Session; the server validates them and sends text references to
    the active agent's image-reading tools instead of SDK attachments.
    """

    files: NotRequired[dict]
    """文件更新字典（传统字段）。逐步迁出到 attachments，当前兼容保留。"""

    trusted_dirs: NotRequired[list[str]]
    """可信目录列表（权限白名单）。"""

    project_dir: NotRequired[str]
    """项目根目录（稳定身份）。"""

    cwd: NotRequired[str]
    """当前工作目录。"""

    workspace_dir: NotRequired[str]
    """工作空间目录。"""

    supports_user_interaction: NotRequired[bool]
    """客户端是否能处理 ask_user 等用户交互。缺省为 True，兼容现有客户端。"""

    eternal_conversation_enabled: NotRequired[bool]
    """DEPRECATED：旧 Session 的一次性迁移字段。

    新客户端必须在 ``session.create`` 发送 ``persist_session``；本字段不能覆盖
    已初始化 Session 的权威值。
    """

    plan_entry_source: NotRequired[str]
    """plan 模式入口来源（internal use）。

    合法取值见模块级常量 :data:`PLAN_ENTRY_SOURCES`：
    ``PLAN_ENTRY_SOURCE_SLASH_COMMAND``（TUI ``/plan``）或
    ``PLAN_ENTRY_SOURCE_PLAN_TOGGLE``（Web 手动打开开关）。
    前端（TUI ``app-state.ts`` / Web ``useWebSocket.ts``）与后端
    ``AgentWebSocketServer._is_explicit_plan_entry_request`` 必须引用同名字面量，
    否则防重入闸门失效。详见
    ``tests/unit_tests/test_plan_entry_source_contract.py``。
    """

    answers: NotRequired[list]
    """用户交互问答（interrupt resume 场景）。"""

    original_request: NotRequired[str]
    """原始请求（supplement 场景保留）。"""

    session_id: NotRequired[str]
    """会话 ID（Web 前端通过 params 传递，通常由 Message 框架层提取到 request.session_id）。"""

    model_name: NotRequired[str]
    """模型名称（Web 前端可选传递）。"""

    request_id: NotRequired[str]
    """请求 ID（interrupt resume / 问答回复场景关联）。"""

    interrupt_id: NotRequired[str]
    """所答中断的 id，取自 ``chat.ask_user_question`` 事件的同名字段；升级前挂起的会话没有。"""

    source: NotRequired[str]
    """来源标识；回答中断时取 ``gateway.common.interrupt_resume.INTERRUPT_RESUME_SOURCES`` 之一。"""

    is_supplement: NotRequired[bool]
    """是否为补充请求（Gateway 用于判断 supplement 流程）。"""

    supplement_input: NotRequired[str]
    """补充请求的原始输入。"""

    plan_approval_kind: NotRequired[str]
    """team.plan 审批类型（如 plan_approval）。"""

    plan_content: NotRequired[str]
    """team.plan 审批内容。"""

    plan_language: NotRequired[str]
    """team.plan 审批语言（cn / en）。"""

    approval_schema: NotRequired[str]
    """审批 schema（evolution interrupt 场景）。"""

    evolution_meta: NotRequired[dict]
    """进化元数据（evolution interrupt 场景）。"""

    activate_response: NotRequired[dict]
    """auto_harness 激活响应（{interaction_id, action, feedback}）。"""

    team: NotRequired[bool]
    """团队模式布尔标志。"""

    target_team_id: NotRequired[str]
    """当前用户消息明确指定的 Team；Owner 走常规路径，组织 Expert 走定向执行。"""

    run: NotRequired[dict]
    """Run 上下文结构（cron / 定时任务场景由 Gateway 注入）。"""

    cron: NotRequired[dict]
    """定时任务信息（由 Gateway cron scheduler 注入）。"""

    agent_template_name: NotRequired[str]
    """Desired expert package name for this turn ("" clears)."""

    agent_group_name: NotRequired[str]
    """AgentGroup selected for the Team session (non-empty, immutable).

    Mutually exclusive with a non-empty ``skills`` selection, including when
    the AgentGroup is inherited from session metadata on a later request.
    """

    plugin_names: NotRequired[list[str]]
    """Desired plugin package names for this turn ([] clears all)."""

    execution_settings: NotRequired[ExecutionSettings]
    """Code-team execution policy for this turn.

    Supports independent_git_identity (bool) and environment (string/null values).
    The first turn seeds the session record; a later turn merges only the
    fields it carries into the committed record (compare-and-swap), so the
    change applies to the members' next tool calls. Omit it to keep the
    committed policy. The committed value is mirrored to session metadata
    as ``execution_settings`` for clients to restore.
    """

    enable_swarmflow: NotRequired[bool]
    """Whether Swarmflow is enabled for this session's Team mode.

    When True, the server activates the swarmflow orchestration loop for the
    session; when False, it stays off for the request. Omit the field when the
    user never expressed a preference: the server then falls back to the
    session's persisted choice > the enterprise ``default_enabled`` >
    ``config.yaml`` ``enable_swarmflow``. Always sending an explicit ``False``
    occupies the request-params tier and permanently defeats the enterprise
    default.
    """

    swarmflow_budget: NotRequired[int]
    """Swarmflow turn budget (max orchestration turns).

    Only meaningful when ``enable_swarmflow`` is True. Absent means use the
    server default budget.
    """

    team_dispatch_mode: NotRequired[Literal["autonomous", "scheduled"]]
    """Session-level task dispatch mode of the Team (``TeamAgentSpec.dispatch_mode``).

    ``"autonomous"`` puts tasks on the shared board for members to claim;
    ``"scheduled"`` has the leader assign every task to a named member. The
    mode is fixed once the session's team is built, so only the first request
    of a session is expected to change it. Absent keeps the session's
    persisted value (first request falls back to the team config's
    ``dispatch_mode``).
    """

    team_bootstrap_mode: NotRequired[Literal["leader", "framework"]]
    """Session-level team bootstrap mode (``TeamAgentSpec.bootstrap_mode``).

    ``"leader"`` lets the leader build the team with its ``build_team`` tool;
    ``"framework"`` has the runtime build a generic team on start, so the
    leader starts from ``create_task`` with no ``build_team`` step. Only valid
    together with ``team_dispatch_mode="scheduled"`` (the effective dispatch
    mode must be scheduled). Fixed once the session's team is built, like
    ``team_dispatch_mode``; absent keeps the session's persisted value (first
    request falls back to the team config's ``bootstrap_mode``).
    """

    team_leader_harness: NotRequired[Literal["jiuwen", "claude", "codex"]]
    """Session-level harness the Team leader runs on (``LeaderSpec.cli_agent``).

    ``"jiuwen"`` is the native DeepAgent leader; ``"claude"`` / ``"codex"``
    run the leader on that third-party harness, which must be enabled under
    the team's ``external_cli_agents``. Fixed once the session's team is
    built: a later different value is ignored and the leader keeps its
    harness. Absent keeps the session's persisted value (first request falls
    back to the team config's ``leader.cli_agent``).
    """

    team_enable_hitt: NotRequired[bool]
    """Session-level Human-in-the-Team switch (``TeamAgentSpec.enable_hitt``).

    True opens the HITT capability ceiling so the leader may bring human
    members into the team; False forbids it. Fixed once the session's team is
    built, like ``team_dispatch_mode``; absent keeps the session's persisted
    value (first request falls back to the team config's ``enable_hitt``).
    """
