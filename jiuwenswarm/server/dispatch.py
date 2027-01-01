# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""WebSocket 查表：请求类型 → 业务函数。

只给 WebSocket 用。HTTP 以后按路由直接调用 handlers，不经过这张表。
还没搬出 WebSocket 类的请求不会出现在表里，仍走原来的判断。
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable

from jiuwenswarm.common.schema.message import BACKGROUND_TASK_METHODS, ReqMethod
from jiuwenswarm.server.handlers.background_tasks import handle_background_task
from jiuwenswarm.server.context import RequestContext
from jiuwenswarm.server.handlers.agents import (
    handle_agents_create,
    handle_agents_delete,
    handle_agents_disable,
    handle_agents_enable,
    handle_agents_get,
    handle_agents_list,
    handle_agents_tools_list,
    handle_agents_update,
)
from jiuwenswarm.server.handlers.bootstrap import (
    handle_initialize,
    handle_session_create,
    handle_session_fork,
)
from jiuwenswarm.server.handlers.video_conversation import handle_video_conversation_append
from jiuwenswarm.server.handlers.expert_team_batch import handle_expert_teams_add
from jiuwenswarm.server.handlers.chat import handle_chat_cancel
from jiuwenswarm.server.handlers.cron_gateway import handle_cron_gateway_callback
from jiuwenswarm.server.handlers.a4p import handle_a4p_request
from jiuwenswarm.server.handlers.organization import (
    handle_org_snapshot,
    handle_team_list,
)
from jiuwenswarm.server.handlers.commands import (
    handle_command_add_dir,
    handle_command_btw,
    handle_command_chrome,
    handle_command_compact,
    handle_command_compact_partial,
    handle_command_compact_status,
    handle_command_context,
    handle_command_diff,
    handle_command_model,
    handle_command_recap,
    handle_command_resume,
    handle_command_session,
    handle_command_simplify,
    handle_command_status,
    handle_command_workflows,
)
from jiuwenswarm.server.handlers.gateway_adapter_http import handle_gateway_adapter
from jiuwenswarm.server.handlers.recommendation import handle_recommendation
from jiuwenswarm.server.handlers.extensions import (
    handle_extensions_delete,
    handle_extensions_import,
    handle_extensions_list,
    handle_extensions_toggle,
    handle_harness_packages_activate,
    handle_harness_packages_deactivate,
    handle_harness_packages_delete,
    handle_harness_packages_get,
    handle_harness_packages_scan,
    handle_hooks_list,
)
from jiuwenswarm.server.handlers.mcp import handle_command_mcp
from jiuwenswarm.server.handlers.mcp_hub import handle_mcp_request
from jiuwenswarm.server.handlers.ops import (
    handle_agent_prewarm_sync,
    handle_agent_reload_config,
    handle_auth_credentials_update,
    handle_browser_runtime_restart,
    handle_config_cache_clear,
    handle_proactive_feedback,
    handle_proactive_tick,
)
from jiuwenswarm.server.handlers.permissions import handle_permissions_config
from jiuwenswarm.server.handlers.sandbox import handle_command_sandbox
from jiuwenswarm.server.handlers.schedule import handle_schedule_request
from jiuwenswarm.server.handlers.skills import handle_skills_request
from jiuwenswarm.server.handlers.session import (
    handle_cron_sessions_delete,
    handle_history_append_record,
    handle_history_get,
    handle_project_sessions_lifecycle,
    handle_session_archive,
    handle_session_archived_list,
    handle_session_delete,
    handle_session_equipment_defaults_get,
    handle_session_equipment_defaults_set,
    handle_session_input_intent,
    handle_session_list,
    handle_session_message_continue_queued,
    handle_session_plan_status,
    handle_session_rebind_project,
    handle_session_rename,
    handle_session_rewind,
    handle_session_rewind_context,
    handle_session_switch,
    handle_session_unarchive,
)
from jiuwenswarm.server.handlers.assets import (
    handle_agent_groups_export_local,
    handle_agent_templates_export_local,
    handle_assets_export,
    handle_assets_import,
    handle_assets_stage_url,
)
from jiuwenswarm.server.handlers.session_assets import handle_session_assets_request
from jiuwenswarm.server.handlers.team import (
    handle_swarmflow_control,
    handle_team_binding_create,
    handle_team_binding_generate,
    handle_team_bindings_list,
    handle_team_delete,
    handle_team_history_get,
    handle_team_members_get,
    handle_team_mq_publish,
    handle_team_session_bind,
    handle_team_snapshot,
    handle_team_templates_list,
)

Handler = Callable[[RequestContext], Awaitable[None]]

HANDLERS: dict[ReqMethod, Handler] = {
    ReqMethod.MULTIMODAL_MODELS_LIST: handle_gateway_adapter,
    ReqMethod.MULTIMODAL_MODELS_GET: handle_gateway_adapter,
    ReqMethod.MULTIMODAL_MODELS_UPSERT: handle_gateway_adapter,
    ReqMethod.MULTIMODAL_MODELS_DELETE: handle_gateway_adapter,
    ReqMethod.MULTIMODAL_TOOLS_UPDATE: handle_gateway_adapter,
    ReqMethod.MULTIMODAL_CONFIG_APPLY: handle_gateway_adapter,
    ReqMethod.AGENTS_LIST: handle_agents_list,
    ReqMethod.AGENTS_GET: handle_agents_get,
    ReqMethod.AGENTS_CREATE: handle_agents_create,
    ReqMethod.AGENTS_UPDATE: handle_agents_update,
    ReqMethod.AGENTS_DELETE: handle_agents_delete,
    ReqMethod.AGENTS_ENABLE: handle_agents_enable,
    ReqMethod.AGENTS_DISABLE: handle_agents_disable,
    ReqMethod.AGENTS_TOOLS_LIST: handle_agents_tools_list,
    ReqMethod.EXTENSIONS_LIST: handle_extensions_list,
    ReqMethod.EXTENSIONS_IMPORT: handle_extensions_import,
    ReqMethod.EXTENSIONS_DELETE: handle_extensions_delete,
    ReqMethod.EXTENSIONS_TOGGLE: handle_extensions_toggle,
    ReqMethod.HOOKS_LIST: handle_hooks_list,
    ReqMethod.HARNESS_PACKAGES_GET: handle_harness_packages_get,
    ReqMethod.HARNESS_PACKAGES_SCAN: handle_harness_packages_scan,
    ReqMethod.HARNESS_PACKAGES_ACTIVATE: handle_harness_packages_activate,
    ReqMethod.HARNESS_PACKAGES_DEACTIVATE: handle_harness_packages_deactivate,
    ReqMethod.HARNESS_PACKAGES_DELETE: handle_harness_packages_delete,
    ReqMethod.PERMISSIONS_TOOLS_GET: handle_permissions_config,
    ReqMethod.PERMISSIONS_TOOLS_SET: handle_permissions_config,
    ReqMethod.PERMISSIONS_TOOLS_UPDATE: handle_permissions_config,
    ReqMethod.PERMISSIONS_TOOLS_DELETE: handle_permissions_config,
    ReqMethod.PERMISSIONS_RULES_GET: handle_permissions_config,
    ReqMethod.PERMISSIONS_RULES_CREATE: handle_permissions_config,
    ReqMethod.PERMISSIONS_RULES_UPDATE: handle_permissions_config,
    ReqMethod.PERMISSIONS_RULES_DELETE: handle_permissions_config,
    ReqMethod.PERMISSIONS_APPROVAL_OVERRIDES_GET: handle_permissions_config,
    ReqMethod.PERMISSIONS_APPROVAL_OVERRIDES_DELETE: handle_permissions_config,
    ReqMethod.PERMISSIONS_POLICY_GET: handle_permissions_config,
    ReqMethod.PERMISSIONS_POLICY_SET: handle_permissions_config,
    ReqMethod.PROACTIVE_TICK: handle_proactive_tick,
    ReqMethod.PROACTIVE_FEEDBACK: handle_proactive_feedback,
    ReqMethod.BROWSER_RUNTIME_RESTART: handle_browser_runtime_restart,
    ReqMethod.CONFIG_CACHE_CLEAR: handle_config_cache_clear,
    ReqMethod.VIDEO_CONVERSATION_APPEND: handle_video_conversation_append,
    ReqMethod.AGENT_RELOAD_CONFIG: handle_agent_reload_config,
    ReqMethod.AGENT_PREWARM_SYNC: handle_agent_prewarm_sync,
    ReqMethod.AUTH_CREDENTIALS_UPDATE: handle_auth_credentials_update,
    ReqMethod.COMMAND_WORKFLOWS: handle_command_workflows,
    ReqMethod.COMMAND_ADD_DIR: handle_command_add_dir,
    ReqMethod.COMMAND_CHROME: handle_command_chrome,
    ReqMethod.COMMAND_COMPACT: handle_command_compact,
    ReqMethod.COMMAND_COMPACT_PARTIAL: handle_command_compact_partial,
    ReqMethod.COMMAND_COMPACT_STATUS: handle_command_compact_status,
    ReqMethod.COMMAND_CONTEXT: handle_command_context,
    ReqMethod.COMMAND_RECAP: handle_command_recap,
    ReqMethod.COMMAND_BTW: handle_command_btw,
    ReqMethod.COMMAND_DIFF: handle_command_diff,
    ReqMethod.COMMAND_SIMPLIFY: handle_command_simplify,
    ReqMethod.COMMAND_MODEL: handle_command_model,
    ReqMethod.COMMAND_RESUME: handle_command_resume,
    ReqMethod.COMMAND_SESSION: handle_command_session,
    ReqMethod.COMMAND_STATUS: handle_command_status,
    ReqMethod.COMMAND_SANDBOX: handle_command_sandbox,
    ReqMethod.COMMAND_MCP: handle_command_mcp,
    ReqMethod.MCP_LIST: handle_mcp_request,
    ReqMethod.MCP_SHOW: handle_mcp_request,
    ReqMethod.MCP_INSTALL: handle_mcp_request,
    ReqMethod.MCP_SOURCES_PROVIDERS: handle_mcp_request,
    ReqMethod.MCP_UNINSTALL: handle_mcp_request,
    ReqMethod.MCP_CONNECT: handle_mcp_request,
    ReqMethod.MCP_WAIT_AUTH: handle_mcp_request,
    ReqMethod.MCP_CANCEL_CONNECT: handle_mcp_request,
    ReqMethod.MCP_DISCONNECT: handle_mcp_request,
    ReqMethod.MCP_REGISTER_CUSTOM: handle_mcp_request,
    ReqMethod.MCP_DELETE_CUSTOM: handle_mcp_request,
    ReqMethod.MCP_IMPORT_LOCAL: handle_mcp_request,
    ReqMethod.MCP_SAVE_CREDENTIALS: handle_mcp_request,
    # Gateway → Agent 的 cron 回执 / 快照：企业版 HTTP 专用网址与 WS 共用。
    ReqMethod.CRON_COMMAND_ACK: handle_cron_gateway_callback,
    ReqMethod.CRON_RUN_NOW_ACK: handle_cron_gateway_callback,
    ReqMethod.CRON_JOBS_SYNC: handle_cron_gateway_callback,
    ReqMethod.SCHEDULE_CHECK_CONFIG: handle_schedule_request,
    ReqMethod.SCHEDULE_UPDATE_CONFIG: handle_schedule_request,
    ReqMethod.SCHEDULE_CREATE: handle_schedule_request,
    ReqMethod.SCHEDULE_RUN: handle_schedule_request,
    ReqMethod.SCHEDULE_LIST: handle_schedule_request,
    ReqMethod.SCHEDULE_STATUS: handle_schedule_request,
    ReqMethod.SCHEDULE_LOGS: handle_schedule_request,
    ReqMethod.SCHEDULE_CANCEL: handle_schedule_request,
    ReqMethod.SCHEDULE_DELETE: handle_schedule_request,
    ReqMethod.ISSUE_WATCH_ONCE: handle_schedule_request,
    ReqMethod.ISSUE_STATE_LIST: handle_schedule_request,
    ReqMethod.ISSUE_DELETE: handle_schedule_request,
    ReqMethod.ISSUE_MATRIX: handle_schedule_request,
    ReqMethod.CHAT_CANCEL: handle_chat_cancel,
    ReqMethod.INITIALIZE: handle_initialize,
    ReqMethod.SESSION_CREATE: handle_session_create,
    ReqMethod.SESSION_FORK: handle_session_fork,
    ReqMethod.SESSION_LIST: handle_session_list,
    ReqMethod.SESSION_RENAME: handle_session_rename,
    ReqMethod.SESSION_DELETE: handle_session_delete,
    # session.assets.remove 暂不提供 HTTP。 gateway中 DELETE 一条因协议枚举缺失不可达
    ReqMethod.SESSION_ASSETS_LIST: handle_session_assets_request,
    ReqMethod.SESSION_ASSETS_REGISTER: handle_session_assets_request,
    ReqMethod.SESSION_ASSETS_RENAME: handle_session_assets_request,
    # 统一资产导入导出（技能/专家/专家团/插件共用）。HTTP 北向经本表；
    # WS 入口在 agent_adapter/interface.py，两条入口共用编排层与错误收敛。
    # assets.stage_local 有意不在此注册：桌面本机路径暂存仅走 WS 入口
    # （pod_rest_map 未声明 REST 路由，HTTP 北向不可达），使 HTTP 面在
    # 构造上不具备「按服务端任意路径复制 .zip」能力，与被它替代的旧
    # agent_templates.import_local（同为 WS-only）暴露面一致。
    ReqMethod.ASSETS_EXPORT: handle_assets_export,
    ReqMethod.ASSETS_IMPORT: handle_assets_import,
    ReqMethod.ASSETS_STAGE_URL: handle_assets_stage_url,
    # v0.2.11 发布说明公示的专家/专家团导出方法名，与 assets.export 共用编排层。
    ReqMethod.AGENT_TEMPLATES_EXPORT_LOCAL: handle_agent_templates_export_local,
    ReqMethod.AGENT_GROUPS_EXPORT_LOCAL: handle_agent_groups_export_local,
    # 企业版 HTTP：与 WS ``_handle_lifecycle_request`` 同契约，否则
    # Gateway mapped 路由南向落到 agentserver 时 HANDLERS 缺项 → HTTP_METHOD_NOT_HANDLED。
    ReqMethod.SESSION_ARCHIVE: handle_session_archive,
    ReqMethod.SESSION_UNARCHIVE: handle_session_unarchive,
    ReqMethod.SESSION_ARCHIVED_LIST: handle_session_archived_list,
    ReqMethod.PROJECT_SESSIONS_ARCHIVE: handle_project_sessions_lifecycle,
    ReqMethod.PROJECT_SESSIONS_DELETE_ARCHIVED: handle_project_sessions_lifecycle,
    ReqMethod.CRON_SESSIONS_DELETE: handle_cron_sessions_delete,
    ReqMethod.SESSION_REBIND_PROJECT: handle_session_rebind_project,
    ReqMethod.SESSION_SWITCH: handle_session_switch,
    ReqMethod.SESSION_PLAN_STATUS: handle_session_plan_status,
    **dict.fromkeys(BACKGROUND_TASK_METHODS, handle_background_task),
    ReqMethod.SESSION_INPUT_INTENT: handle_session_input_intent,
    ReqMethod.SESSION_MESSAGE_CONTINUE_QUEUED: handle_session_message_continue_queued,
    ReqMethod.SESSION_REWIND: handle_session_rewind,
    ReqMethod.SESSION_REWIND_AND_RESTORE: handle_session_rewind,
    ReqMethod.SESSION_REWIND_COMPACT: handle_session_rewind,
    ReqMethod.SESSION_REWIND_CONTEXT: handle_session_rewind_context,
    ReqMethod.SESSION_EQUIPMENT_DEFAULTS_GET: handle_session_equipment_defaults_get,
    ReqMethod.SESSION_EQUIPMENT_DEFAULTS_SET: handle_session_equipment_defaults_set,
    ReqMethod.HISTORY_GET: handle_history_get,
    ReqMethod.HISTORY_APPEND_RECORD: handle_history_append_record,
    ReqMethod.TEAM_TEMPLATES_LIST: handle_team_templates_list,
    ReqMethod.TEAM_BINDINGS_LIST: handle_team_bindings_list,
    ReqMethod.TEAM_BINDING_CREATE: handle_team_binding_create,
    ReqMethod.TEAM_BINDING_GENERATE: handle_team_binding_generate,
    ReqMethod.TEAM_SESSION_BIND: handle_team_session_bind,
    ReqMethod.TEAM_DELETE: handle_team_delete,
    ReqMethod.TEAM_SNAPSHOT: handle_team_snapshot,
    ReqMethod.TEAM_LIST: handle_team_list,
    ReqMethod.ORG_SNAPSHOT: handle_org_snapshot,
    ReqMethod.ORG_EXPERT_TEAMS_ADD: handle_expert_teams_add,
    ReqMethod.A4P_CONFIG_GET: handle_a4p_request,
    ReqMethod.A4P_CONFIG_UPDATE: handle_a4p_request,
    # 企业版 Gateway→Pod HTTP：授权 complete/reject 等必须进 HANDLERS，
    # 否则 pod_rest_map 有路由也会被判成 HTTP_METHOD_NOT_HANDLED。
    ReqMethod.A4P_AUTHORIZATION_COMPLETE: handle_a4p_request,
    ReqMethod.A4P_AUTHORIZATION_REJECT: handle_a4p_request,
    ReqMethod.A4P_AUTHORIZATION_REPREPARE: handle_a4p_request,
    ReqMethod.A4P_AUTHORIZATION_PENDING: handle_a4p_request,
    ReqMethod.TEAM_MQ_PUBLISH: handle_team_mq_publish,
    ReqMethod.TEAM_HISTORY_GET: handle_team_history_get,
    ReqMethod.TEAM_MEMBERS_GET: handle_team_members_get,
    ReqMethod.SWARMFLOW_PAUSE: handle_swarmflow_control,
    ReqMethod.SWARMFLOW_RESUME: handle_swarmflow_control,
    ReqMethod.SWARMFLOW_STOP: handle_swarmflow_control,
    # 项目域在 AgentServer 的 ProjectAdapter。WebSocket 先走适配器注册表；
    # 这里登记是为了让 HTTP 专用网址能调用同一份适配器。
    ReqMethod.PROJECT_LIST: handle_gateway_adapter,
    ReqMethod.PROJECT_INFO: handle_gateway_adapter,
    ReqMethod.PROJECT_GET_SESSIONS: handle_gateway_adapter,
    ReqMethod.PROJECT_GET_CRON_SESSIONS: handle_gateway_adapter,
    ReqMethod.PROJECT_PINNED_SESSIONS: handle_gateway_adapter,
    ReqMethod.PROJECT_CREATE: handle_gateway_adapter,
    ReqMethod.PROJECT_RENAME: handle_gateway_adapter,
    ReqMethod.PROJECT_PIN: handle_gateway_adapter,
    ReqMethod.PROJECT_REMOVE: handle_gateway_adapter,
    ReqMethod.PROJECT_RESTORE: handle_gateway_adapter,
    # 核对定时任务所属项目，以及项目现在能不能跑。都在 ProjectAdapter。
    ReqMethod.PROJECT_CRON_RESOLVE_BINDING: handle_gateway_adapter,
    ReqMethod.PROJECT_LIFECYCLE: handle_gateway_adapter,
    # 文件 HTTP 与 WebSocket 复用同一个 WorkspaceFileAdapter。
    ReqMethod.MEDIA_PERSIST: handle_gateway_adapter,
    ReqMethod.MEDIA_DISCARD: handle_gateway_adapter,
    ReqMethod.DOCUMENT_PERSIST: handle_gateway_adapter,
    ReqMethod.DOCUMENT_FORMATS: handle_gateway_adapter,
    ReqMethod.FILE_IMPORT_URL: handle_gateway_adapter,
    ReqMethod.FILE_UPLOAD_CHUNK: handle_gateway_adapter,
    ReqMethod.FILE_DOWNLOAD_VERIFIED_CHUNK: handle_gateway_adapter,
    ReqMethod.FILE_READ_UPLOAD_CHUNK: handle_gateway_adapter,
    ReqMethod.WORKSPACE_TREE: handle_gateway_adapter,
    ReqMethod.WORKSPACE_PREVIEW: handle_gateway_adapter,
    ReqMethod.WORKSPACE_USAGE: handle_gateway_adapter,
    ReqMethod.WORKSPACE_ENTRIES_DELETE: handle_gateway_adapter,
    # download 与 tree/preview 等同走 WorkspaceFileAdapter；漏登会导致
    # Gateway→Pod HTTP 回 HTTP_METHOD_NOT_HANDLED（对齐 !7494）。
    ReqMethod.WORKSPACE_DOWNLOAD: handle_gateway_adapter,
    ReqMethod.WORKSPACE_QUOTA_POLICY_REFRESH: handle_gateway_adapter,
    # 语言配置在 AgentServer 的 ConfigAdapter。企业版 runtime 客户端会转发到这里。
    ReqMethod.MEMORY_PORTAL_OPEN: handle_gateway_adapter,
    ReqMethod.LOCALE_GET_CONF: handle_gateway_adapter,
    ReqMethod.LOCALE_SET_CONF: handle_gateway_adapter,
    # 企业版模型下拉持久化：pod_rest_map 有路由时 HANDLERS 必须有项，
    # 否则 Gateway→Pod HTTP 会 HTTP_METHOD_NOT_HANDLED（前端表现为「请求失败」）。
    ReqMethod.SESSION_SELECTION_SET: handle_gateway_adapter,
    # 企业版输入框推荐：pod_rest_map 有 recommendation.job 时 HANDLERS 必须有项。
    ReqMethod.RECOMMENDATION: handle_recommendation,
    # 会话元数据和置顶都在 AgentServer 的 SessionAdapter。
    ReqMethod.SESSION_GET_METADATA: handle_gateway_adapter,
    ReqMethod.SESSION_PIN: handle_gateway_adapter,
    # 技能相关在 AgentServer 的 SkillManager。WebSocket 经 process_message；
    # 这里登记是为了让 HTTP 专用网址走同一条路径（method_has_http_handler 依赖本表）。
    # 凡 pod_rest_map.REST_ROUTES 中的 skills.* 都必须登记，否则企业版
    # Gateway→Pod HTTP 会直接回 HTTP_METHOD_NOT_HANDLED（例如 skills.toggle）。
    ReqMethod.SKILLS_LIST: handle_skills_request,
    ReqMethod.SKILLS_LIST_PAGE: handle_skills_request,
    ReqMethod.SKILLS_INSTALLED: handle_skills_request,
    ReqMethod.SKILLS_GET: handle_skills_request,
    ReqMethod.SKILLS_FILES_LIST: handle_skills_request,
    ReqMethod.SKILLS_FILES_GET: handle_skills_request,
    ReqMethod.SKILLS_VERSIONS_LIST: handle_skills_request,
    ReqMethod.SKILLS_TOGGLE: handle_skills_request,
    ReqMethod.SKILLS_INSTALL: handle_skills_request,
    ReqMethod.SKILLS_IMPORT_LOCAL: handle_skills_request,
    ReqMethod.SKILLS_IMPORT_UPLOAD: handle_skills_request,
    ReqMethod.SKILLS_UNINSTALL: handle_skills_request,
    ReqMethod.SKILLS_UNINSTALL_BATCH: handle_skills_request,
    ReqMethod.SKILLS_MARKETPLACE_LIST: handle_skills_request,
    ReqMethod.SKILLS_MARKETPLACE_ADD: handle_skills_request,
    ReqMethod.SKILLS_MARKETPLACE_REMOVE: handle_skills_request,
    ReqMethod.SKILLS_MARKETPLACE_TOGGLE: handle_skills_request,
    ReqMethod.SKILLS_ONLINE_SEARCH: handle_skills_request,
    ReqMethod.SKILLS_SKILLNET_SEARCH: handle_skills_request,
    ReqMethod.SKILLS_SKILLNET_INSTALL: handle_skills_request,
    ReqMethod.SKILLS_SKILLNET_INSTALL_STATUS: handle_skills_request,
    ReqMethod.SKILLS_REBUILD: handle_skills_request,
    ReqMethod.SKILLS_REBUILD_STATUS: handle_skills_request,
    ReqMethod.SKILLS_SKILLNET_EVALUATE: handle_skills_request,
    ReqMethod.SKILLS_CLAWHUB_GET_TOKEN: handle_skills_request,
    ReqMethod.SKILLS_CLAWHUB_SET_TOKEN: handle_skills_request,
    ReqMethod.SKILLS_CLAWHUB_SEARCH: handle_skills_request,
    ReqMethod.SKILLS_CLAWHUB_DOWNLOAD: handle_skills_request,
    ReqMethod.SKILLS_TEAMSKILLS_HUB_INFO: handle_skills_request,
    ReqMethod.SKILLS_TEAMSKILLS_HUB_INIT: handle_skills_request,
    ReqMethod.SKILLS_TEAMSKILLS_HUB_VALIDATE: handle_skills_request,
    ReqMethod.SKILLS_TEAMSKILLS_HUB_PACK: handle_skills_request,
    ReqMethod.SKILLS_TEAMSKILLS_HUB_SEARCH: handle_skills_request,
    ReqMethod.SKILLS_TEAMSKILLS_HUB_INSTALL: handle_skills_request,
    ReqMethod.SKILLS_TEAMSKILLS_HUB_PUBLISH: handle_skills_request,
    ReqMethod.SKILLS_TEAMSKILLS_HUB_DELETE: handle_skills_request,
    ReqMethod.SKILLS_RETRIEVAL_STATUS: handle_skills_request,
    ReqMethod.SKILLS_RETRIEVAL_INDEX_BUILD: handle_skills_request,
    ReqMethod.SKILLS_RETRIEVAL_INDEX_CANCEL: handle_skills_request,
    ReqMethod.SKILLS_RETRIEVAL_SEARCH: handle_skills_request,
    ReqMethod.SKILLS_RETRIEVAL_TREE: handle_skills_request,
    ReqMethod.SKILLS_EVOLUTION_STATUS: handle_skills_request,
    ReqMethod.SKILLS_EVOLUTION_GET: handle_skills_request,
    ReqMethod.SKILLS_EVOLUTION_SAVE: handle_skills_request,
    ReqMethod.SKILLS_SOURCE_PROVIDERS: handle_skills_request,
    ReqMethod.SKILLS_SOURCE_SEARCH: handle_skills_request,
    ReqMethod.SKILLS_SOURCE_INSTALL: handle_skills_request,
    ReqMethod.SKILLS_UPDATES_CHECK: handle_skills_request,
    ReqMethod.SKILLS_UPDATE: handle_skills_request,
}


def _install_enterprise_expert_handlers() -> None:
    """企业版才把专家 HTTP 登记进处理表。个人版不加载该模块。"""
    from jiuwenswarm.enterprise.edition import is_enterprise

    if not is_enterprise():
        return
    from jiuwenswarm.enterprise.capabilities.experts.http_dispatch import (
        install_expert_http_handlers,
    )

    install_expert_http_handlers(HANDLERS)


def _register_enterprise_team_handlers() -> None:
    """企业版才登记团队控制面方法。个人版进程不引用这些 ReqMethod 成员。"""
    from jiuwenswarm.enterprise.edition import is_enterprise

    if not is_enterprise():
        return
    from jiuwenswarm.enterprise.team.handlers import (
        handle_team_create,
        handle_team_get,
        handle_team_member_join,
        handle_team_member_leave,
        handle_team_members_list,
        handle_team_quota_get,
        handle_team_stop,
    )

    HANDLERS.update({
        ReqMethod.TEAM_CREATE: handle_team_create,
        ReqMethod.TEAM_GET: handle_team_get,
        ReqMethod.TEAM_STOP: handle_team_stop,
        ReqMethod.TEAM_MEMBER_JOIN: handle_team_member_join,
        ReqMethod.TEAM_MEMBER_LEAVE: handle_team_member_leave,
        ReqMethod.TEAM_MEMBERS_LIST: handle_team_members_list,
        ReqMethod.TEAM_QUOTA_GET: handle_team_quota_get,
    })


_install_enterprise_expert_handlers()
_register_enterprise_team_handlers()


async def try_dispatch(ctx: RequestContext) -> bool:
    """命中查表就执行并返回 True。没有登记的请求返回 False，交给原来的判断。"""

    handler = HANDLERS.get(ctx.request.req_method) if ctx.request.req_method else None
    if handler is None:
        return False
    from jiuwenswarm.server.context import bind_request_tenant

    async with bind_request_tenant(ctx):
        await handler(ctx)
    return True
