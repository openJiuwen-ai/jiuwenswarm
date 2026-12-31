# Copyright (c) Huawei Technologies Co., Ltd. 2025. All rights reserved.

"""chat.send 参数契约。

本文件定义 chat.send 的参数结构。
"""

from typing import TypedDict, NotRequired


class ChatSendParams(TypedDict, total=False):
    """chat.send 参数契约（TypedDict，供类型标注与文档）。

    说明：
    - content: 用户消息正文（主字段，保留 /skill 等标记原样）
    - query: DEPRECATED. 历史双发字段，将逐步迁移到 content。
            参见 PLAN_chat_send_params_standardization.md §3.3-2。
    - skills: 用户选中的 skill 名列表（当前为 prompt 提示语义，非强制生效）。
    - mode: 运行模式（agent.plan / agent.fast / code.normal / team 等）
    - attachments: 附件列表（@file 等）
    - files: 文件更新字典（传统字段，逐步迁出到 attachments）
    """

    content: str
    """用户消息正文（主字段）。保留 /skill 等标记原样，不剥离。"""

    query: str
    """DEPRECATED: 历史双发字段，当前与 content 同值。

    将逐步废弃，未来统一只用 content。新代码应优先读 content；query 保留为兼容过渡。
    """

    skills: NotRequired[list[str]]
    """用户选中的 skill 名列表（可选）。

    - 来源：TUI/web 前端从 content 提取（如 /doc /review）或 UI 选择器。
    - 语义：当前为 prompt 提示（塞入 user_message_context["skills_to_use"]），
            模型可见但非强制。真正强制生效需 A3 阶段（SkillSelectionRail）。
    - 空列表或缺失：不指定 skill，agent 自主判断。
    """

    mode: NotRequired[str]
    """运行模式。如 agent.plan / agent.fast / code.normal / code.team / team。"""

    rsi_harness_installation_id: NotRequired[str]
    """已安装的会话 Harness 版本。省略时保留选择，空字符串恢复默认。"""

    attachments: NotRequired[list[dict]]
    """附件列表（@file 等）。结构待统一定义。"""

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
    """plan 模式入口来源（internal use）。"""

    answers: NotRequired[list]
    """用户交互问答（interrupt resume 场景）。"""

    original_request: NotRequired[str]
    """原始请求（supplement 场景保留）。"""

    session_id: NotRequired[str]
    """会话 ID（Web 前端通过 params 传递，通常由 Message 框架层提取到 request.session_id）。"""

    model_name: NotRequired[str]
    """模型名称（Web 前端可选传递）。"""

    model_ref: NotRequired[str]
    """模型唯一身份引用；由 relay 下发，优先于 model_name。"""

    reasoning_level: NotRequired[str]
    """会话级思考档位（可选，按请求覆盖模型配置）。

    取值 high / medium / low（auto 不传）；后端按请求合并到 model_config_obj.reasoning_level，
    仅在模型显式配置 ``reasoning_provider`` 或命中既有厂商白名单时注入，否则只剥离不透传。
    """

    selected_context_window_tokens: NotRequired[int]
    """卡片当前选用的上下文窗口（token 正整数）。

    OfficeAce 卡片档位经 chat.send 下发；合法时优先生效为压缩分母。
    缺省时回退 catalog ``models.defaults[].context_window_tokens``，再否则内置表→200000。
    禁止写入 ``model_config_obj``（会进入厂商请求）。
    """

    request_id: NotRequired[str]
    """请求 ID（interrupt resume / 问答回复场景关联）。"""

    source: NotRequired[str]
    """来源标识（如 permission_interrupt / confirm_interrupt / ask_user_interrupt / evolution_interrupt）。"""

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

    run: NotRequired[dict]
    """Run 上下文结构（cron / 定时任务场景由 Gateway 注入）。"""

    cron: NotRequired[dict]
    """定时任务信息（由 Gateway cron scheduler 注入）。"""

    metadata: NotRequired[dict]
    """客户端随 chat.send 携带的请求级元数据（web 前端 useWebSocket 的
    chat.send 构造点按会话注入）。

    当前消费面：mcp_app_contexts 单键（MCP App 状态回流，ui/update-model-context
    快照），经读取座 turn_metadata_with_mcp_app_context 提取并入 turn metadata，
    其余键零外溢（迁移边界，见 mcp_app_context.py 读取座 docstring）。
    """
