# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""JiuwenSwarm request methods and shared E2A message types.

ReqMethod is maintained locally. Its wire values are copied from the pinned
E2A catalog together with the methods previously registered by this module.
New AgentServer methods do not require changing the E2A enum or dependency pin.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

from e2a.message import (  # noqa: F401
    PROMPT_SUGGESTION_READY_EVENT,
    SESSION_REQUEST_COMPLETED_EVENT,
    TEAM_ATTACH_ONLY_PARAM,
    TOPIC_STARTERS_CONTROL_CHANGED_EVENT,
    TOPIC_STARTERS_READY_EVENT,
    EventType,
    Message as ProtocolMessage,
    Mode,
)


class ReqMethod(Enum):
    INITIALIZE = "initialize"
    ACP_TOOL_RESPONSE = "acp.tool_response"

    CHAT_SEND = "chat.send"
    CHAT_RESUME = "chat.resume"
    CHAT_CANCEL = "chat.interrupt"
    CHAT_ANSWER = "chat.user_answer"
    PROMPT_SUGGESTION_CANCEL = "prompt_suggestion.cancel"
    CHAT_SWARMFLOW_REPLY = "chat.swarmflow_reply"
    SSH_RELAY = "ssh.relay"
    HISTORY_GET = "history.get"
    GROUP_CREATE = "group.create"
    GROUP_DELETE = "group.delete"
    GROUP_LIST = "group.list"
    GROUP_GET = "group.get"
    GROUP_UPDATE = "group.update"
    GROUP_MEMBER_ADD = "group.member.add"
    GROUP_MEMBER_REMOVE = "group.member.remove"
    GROUP_HISTORY_GET = "group.history.get"
    COMMAND_BTW = "command.btw"
    COMMAND_ADD_DIR = "command.add_dir"
    COMMAND_CHROME = "command.chrome"
    COMMAND_COMPACT = "command.compact"
    COMMAND_COMPACT_PARTIAL = "command.compact_partial"
    COMMAND_COMPACT_STATUS = "command.compact.status"
    COMMAND_CONTEXT = "command.context"
    COMMAND_RECAP = "command.recap"
    COMMAND_DIFF = "command.diff"
    COMMAND_SIMPLIFY = "command.simplify"
    COMMAND_MCP = "command.mcp"
    COMMAND_MODEL = "command.model"
    COMMAND_RESUME = "command.resume"
    COMMAND_SANDBOX = "command.sandbox"
    COMMAND_SESSION = "command.session"
    COMMAND_WORKFLOWS = "command.workflows"
    COMMAND_STATUS = "command.status"
    SWARMFLOW_PAUSE = "swarmflow.pause"
    SWARMFLOW_RESUME = "swarmflow.resume"
    SWARMFLOW_STOP = "swarmflow.stop"

    CONFIG_GET = "config.get"
    MODE_SET = "mode.set"
    MODE_GET = "mode.get"
    SESSION_PERMISSION_SET = "session.permission.set"
    SESSION_PERMISSION_GET = "session.permission.get"
    CONFIG_MOA_STATUS = "config.moa_status"
    CONFIG_SET = "config.set"
    CONFIG_SAVE_ALL = "config.save_all"
    CONFIG_VALIDATE_MODEL = "config.validate_model"
    MULTIMODAL_MODELS_LIST = "multimodal.models.list"
    MULTIMODAL_MODELS_GET = "multimodal.models.get"
    MULTIMODAL_MODELS_UPSERT = "multimodal.models.upsert"
    MULTIMODAL_MODELS_DELETE = "multimodal.models.delete"
    MULTIMODAL_TOOLS_UPDATE = "multimodal.tools.update"
    MULTIMODAL_CONFIG_APPLY = "multimodal.config.apply"
    MODELS_LIST = "models.list"
    MODELS_ZEN_ENTRIES = "models.zen_entries"
    MODELS_ZEN_WARM = "models.zen_warm"
    MODELS_GET = "models.get"
    MODELS_REPLACE_ALL = "models.replace_all"
    MODELS_VALIDATE = "models.validate"
    MODELS_UPSERT = "models.upsert"
    MODELS_DELETE = "models.delete"
    MODELS_REFERENCES = "models.references"
    MODEL_GROUPS_LIST = "model_groups.list"
    MODEL_GROUPS_UPSERT = "model_groups.upsert"
    MODEL_GROUPS_DELETE = "model_groups.delete"
    SESSION_SELECTION_SET = "session.selection.set"
    LOCALE_GET_CONF = "locale.get_conf"
    LOCALE_SET_CONF = "locale.set_conf"
    CHANNEL_GET = "channel.get"

    SESSION_LIST = "session.list"
    SESSION_GET_METADATA = "session.get_metadata"
    SESSION_MESSAGE_CONTINUE_QUEUED = "session.message.continue_queued"
    SESSION_PLAN_STATUS = "session.plan_status"
    BACKGROUND_TASK_LIST = "background_task.list"
    BACKGROUND_TASK_CANCEL = "background_task.cancel"
    BACKGROUND_TASK_REMOVE = "background_task.remove"
    BACKGROUND_TASK_MOVE = "background_task.move_to_background"
    SESSION_PIN = "session.pin"
    SESSION_COLOR_SET = "session.color_set"
    SESSION_PREVIEW = "session.preview"
    SESSION_CREATE = "session.create"
    SESSION_SWITCH = "session.switch"
    SESSION_DETACH = "session.detach"
    SESSION_DELETE = "session.delete"
    SESSION_INPUT_INTENT = "session.input.intent"
    SESSION_RENAME = "session.rename"
    SESSION_FORK = "session.fork"
    SESSION_REBIND_PROJECT = "session.rebind_project"
    SESSION_REWIND = "session.rewind"
    SESSION_REWIND_AND_RESTORE = "session.rewind_and_restore"
    SESSION_REWIND_CONTEXT = "session.rewind_context"
    SESSION_REWIND_COMPACT = "session.rewind_compact"
    SESSION_RESTORE_FILES = "session.restore_files"
    HISTORY_LIST_TURNS = "history.list_turns"
    HISTORY_APPEND_RECORD = "history.append_record"
    # Tool revert of a web session (agent-core harness.revert, JIUWENSWARM_TOOL_REVERT=1).
    REVERT_ROUNDS = "revert.rounds"
    REVERT_PLAN = "revert.plan"
    REVERT_APPLY = "revert.apply"
    REVERT_DECLINE = "revert.decline"
    TEAM_TEMPLATES_LIST = "team.templates.list"
    TEAM_BINDINGS_LIST = "team.bindings.list"
    TEAM_BINDING_CREATE = "team.binding.create"
    TEAM_BINDING_GENERATE = "team.binding.generate"
    TEAM_SESSION_BIND = "team.session.bind"
    TEAM_DELETE = "team.delete"

    PATH_GET = "path.get"
    PATH_SET = "path.set"
    PATH_SELECT_DIRECTORY = "path.select_directory"
    PATH_SELECT_FILES = "path.select_files"

    BROWSER_RUNTIME_RESTART = "browser.runtime_restart"

    CONFIG_CACHE_CLEAR = "config.cache_clear"
    AGENT_RELOAD_CONFIG = "agent.reload_config"
    AGENT_PREWARM_SYNC = "agent.prewarm.sync"
    # Gateway → AgentServer：登录模型凭据续期后的新 token / 会话注销后的撤销
    AUTH_CREDENTIALS_UPDATE = "auth.credentials.update"

    MEMORY_PORTAL_OPEN = "memory.portal.open"
    MEMORY_COMPUTE = "memory.compute"
    # TUI memory management (Phase 3: execute in the target AgentServer's
    # injected user directory; Gateway only forwards the request).
    MEMORY_LIST = "memory.list"
    MEMORY_EDIT = "memory.edit"
    MEMORY_STATUS = "memory.status"
    MEMORY_TOGGLE = "memory.toggle"
    MEMORY_OPEN = "memory.open"

    # Project domain (Phase 3).  The Gateway routes these calls but all
    # project-store and session-metadata access happens in AgentServer.
    PROJECT_INFO = "project.info"
    PROJECT_PINNED_SESSIONS = "project.pinned_sessions"
    PROJECT_GET_SESSIONS = "project.get_sessions"
    PROJECT_GET_CRON_SESSIONS = "project.get_cron_sessions"
    # Resolve a cron project's binding in the selected AgentServer directory.
    # Gateway keeps the job store/scheduler but must not inspect user projects.
    PROJECT_CRON_RESOLVE_BINDING = "project.cron.resolve_binding"
    PROJECT_LIST = "project.list"
    PROJECT_CREATE = "project.create"
    PROJECT_RENAME = "project.rename"
    PROJECT_PIN = "project.pin"
    SESSION_ARCHIVE = "session.archive"
    SESSION_UNARCHIVE = "session.unarchive"
    SESSION_ARCHIVED_LIST = "session.archived.list"
    CRON_SESSIONS_DELETE = "cron.sessions.delete"
    PROJECT_REMOVE = "project.remove"
    PROJECT_RESTORE = "project.restore"
    PROJECT_LIFECYCLE = "project.lifecycle"
    PROJECT_SESSIONS_ARCHIVE = "project.sessions.archive"
    PROJECT_SESSIONS_DELETE_ARCHIVED = "project.sessions.delete_archived"
    PROJECT_GIT_STATUS = "project.git.status"
    PROJECT_GIT_PROBE = "project.git.probe"
    PROJECT_GIT_INIT = "project.git.init"
    PROJECT_GIT_SWITCH_BRANCH = "project.git.switch_branch"
    PROJECT_GIT_CREATE_BRANCH = "project.git.create_branch"
    PROJECT_GIT_COMMIT = "project.git.commit"
    PROJECT_GIT_PUSH = "project.git.push"
    PROJECT_GIT_DIFF_STATUS = "project.git.diff_status"
    PROJECT_GIT_TURN_DIFF_LIST = "project.git.turn_diff_list"
    PROJECT_GIT_TURN_DIFF = "project.git.turn_diff"
    PROJECT_GIT_DISCARD_TURN_CHANGES = "project.git.discard_turn_changes"
    PROJECT_GIT_REDO_TURN_CHANGES = "project.git.redo_turn_changes"

    # Designer execution graph (canvas + subagent orchestration shell)
    DESIGNER_WORKSPACE_CREATE = "designer.workspace.create"
    DESIGNER_WORKSPACE_GET = "designer.workspace.get"
    DESIGNER_WORKSPACE_SESSION_CREATE = "designer.workspace.session.create"
    DESIGNER_WORKSPACE_SESSION_COMPOSE = "designer.workspace.session.compose"
    DESIGNER_GRAPH_GET = "designer.graph.get"
    DESIGNER_GRAPH_LIST = "designer.graph.list"
    DESIGNER_GRAPH_SAVE = "designer.graph.save"
    DESIGNER_GRAPH_BOOTSTRAP = "designer.graph.bootstrap"
    DESIGNER_GRAPH_PATCH = "designer.graph.patch"
    DESIGNER_GRAPH_CHAT = "designer.graph.chat"
    DESIGNER_MEDIA_CAPABILITIES = "designer.media.capabilities"
    DESIGNER_RUN_START = "designer.run.start"
    DESIGNER_RUN_GET = "designer.run.get"
    DESIGNER_RUN_PAUSE = "designer.run.pause"
    DESIGNER_RUN_CANCEL = "designer.run.cancel"
    DESIGNER_RUN_CHOOSE_OUTPUT = "designer.run.choose_output"

    PROACTIVE_TICK = "proactive.tick"  # Trigger proactive recommendation tick (from Cron)
    PROACTIVE_FEEDBACK = "proactive.feedback"  # User feedback on proactive recommendation (like/dislike)
    COMMAND_GOAL = "command.goal"
    COMMANDS_LIST = "commands.list"

    FILES_LIST = "files.list"
    FILES_GET = "files.get"

    # 媒体/文档附件（Phase 2 WorkspaceFileAdapter）
    MEDIA_PERSIST = "media.persist"
    # 丢弃尚未发送的会话 uploads 副本。只删当前会话 uploads 内的普通文件。
    MEDIA_DISCARD = "media.discard"
    DOCUMENT_PERSIST = "document.persist"
    DOCUMENT_FORMATS = "document.formats"
    # chat.send 上行外部 url 文件导入（Phase 2：AgentServer 下载落盘注入目录，Gateway 不落盘）
    FILE_IMPORT_URL = "file.import_url"
    # 分块上传：用于 AgentOS 多用户场景的大文件，避免单个 E2A WebSocket 帧超过限制。
    FILE_UPLOAD_CHUNK = "file.upload_chunk"
    # Smart Approval sealed assets: validate and read one bounded chunk in the
    # routed AgentServer. Gateway must never authorize these from token paths.
    FILE_DOWNLOAD_VERIFIED_CHUNK = "file.download_verified_chunk"

    # IM 平台附件落盘（Phase 3：Gateway 下载字节后经 base64 交给 AgentServer
    # 落盘至其注入目录的 <平台>_files/downloads/，Gateway 不直写用户目录）
    IM_FILE_PERSIST = "im.file_persist"

    # Gateway cron 单源的只读内存快照。AgentServer 只消费该快照供本轮
    # cron 工具查询/更新，不持久化、不恢复、更不会启动本地调度器。
    CRON_JOBS_SYNC = "cron.jobs.sync"
    CRON_COMMAND_ACK = "cron.command.ack"
    CRON_RUN_NOW_ACK = "cron.run_now.ack"

    # Gateway owns voice task records; AgentServer returns execution facts/files.
    VOICE_TASK_CHECKPOINT_ACK = "voice.task.checkpoint.ack"
    VOICE_TASK_FILES = "voice.task.files"
    VIDEO_CONVERSATION_APPEND = "video.conversation.append"

    # HarmonyOS TUI DevEco bootstrap（Phase 3：用户态在目标 AgentServer 注入目录执行）
    HARMONYOS_PROJECT_INIT = "harmonyos.project_init"
    HARMONYOS_DEV_INIT = "harmonyos.dev_init"

    TTS_SYNTHESIZE = "tts.synthesize"

    AGENTS_LIST = "agents.list"
    AGENTS_GET = "agents.get"
    AGENTS_CREATE = "agents.create"
    AGENTS_UPDATE = "agents.update"
    AGENTS_DELETE = "agents.delete"
    AGENTS_ENABLE = "agents.enable"
    AGENTS_DISABLE = "agents.disable"
    AGENTS_TOOLS_LIST = "agents.tools_list"
    AGENT_SWITCH = "3rdagent.switch"
    AGENT_LIST = "3rdagent.list"
    AGENT_WEB = "3rdagent.web"

    # Unified asset publishing; dispatched by AgentServer independently of chats.
    ASSETS_PUBLISH_DESCRIBE = "assets.publish.describe"
    ASSETS_EXPORT = "assets.export"
    ASSETS_IMPORT = "assets.import"
    ASSETS_STAGE_LOCAL = "assets.stage_local"
    ASSETS_STAGE_URL = "assets.stage_url"
    ASSETS_PUBLISH_PREPARE = "assets.publish.prepare"
    ASSETS_PUBLISH_COMMIT = "assets.publish.commit"
    ASSETS_PUBLISH_STATUS = "assets.publish.status"
    ASSETS_PUBLISH_RECORDS = "assets.publish.records"
    ASSETS_PUBLISH_LOCAL_STATUS = "assets.publish.local_status"

    # mcp management.
    MCP_LIST = "mcp.list"
    MCP_SHOW = "mcp.show"
    MCP_INSTALL = "mcp.install"
    MCP_UNINSTALL = "mcp.uninstall"
    MCP_CONNECT = "mcp.connect"
    MCP_WAIT_AUTH = "mcp.wait_auth"
    MCP_OAUTH_START = "mcp.oauth.start"
    MCP_SOURCES_PROVIDERS = "mcp.sources.providers"
    MCP_CANCEL_CONNECT = "mcp.cancel_connect"
    MCP_DISCONNECT = "mcp.disconnect"
    MCP_REGISTER_CUSTOM = "mcp.register_custom"
    MCP_DELETE_CUSTOM = "mcp.delete_custom"
    MCP_IMPORT_LOCAL = "mcp.import_local"
    MCP_SAVE_CREDENTIALS = "mcp.save_credentials"

    SKILLS_MARKETPLACE_LIST = "skills.marketplace.list"
    SKILLS_LIST = "skills.list"
    SKILLS_LIST_PAGE = "skills.list_page"
    SKILLS_INSTALLED = "skills.installed"
    SKILLS_GET = "skills.get"
    SKILLS_VERSIONS_LIST = "skills.versions.list"
    SKILLS_FILES_LIST = "skills.files.list"
    SKILLS_FILES_GET = "skills.files.get"
    SKILLS_REBUILD = "skills.rebuild"
    SKILLS_REBUILD_STATUS = "skills.rebuild_status"
    SKILLS_TOGGLE = "skills.toggle"
    # Per-workspace Skill visibility (team mode): the Skill entities themselves
    # live in exactly one global library, so who may see which Skill is metadata
    # stored next to a member / team workspace rather than a directory layout.
    SKILLS_VISIBILITY_GET = "skills.visibility.get"
    SKILLS_VISIBILITY_SET = "skills.visibility.set"
    SKILLS_VISIBILITY_UPDATE = "skills.visibility.update"
    SKILLS_INSTALL = "skills.install"
    SKILLS_PACK_MEMBER_INSTALL = "skills.pack_member.install"
    SKILLS_IMPORT_LOCAL = "skills.import_local"
    SKILLS_IMPORT_UPLOAD = "skills.import_upload"
    SKILLS_UPLOAD_STAGE = "skills.upload.stage"
    SKILLS_UPLOAD_FINALIZE = "skills.upload.finalize"
    SKILLS_CREATE_FROM_KNOWLEDGE = "skills.create_from_knowledge"
    SKILLS_MARKETPLACE_ADD = "skills.marketplace.add"
    SKILLS_MARKETPLACE_REMOVE = "skills.marketplace.remove"
    SKILLS_MARKETPLACE_TOGGLE = "skills.marketplace.toggle"
    SKILLS_UNINSTALL = "skills.uninstall"
    SKILLS_UNINSTALL_BATCH = "skills.uninstall_batch"
    SKILLS_ONLINE_SEARCH = "skills.online_search.search"
    SKILLS_ONLINE_SEARCH_INSTALL = "skills.online_search.install"
    SKILLS_SKILLNET_SEARCH = "skills.skillnet.search"
    SKILLS_SKILLNET_INSTALL = "skills.skillnet.install"
    SKILLS_SKILLNET_INSTALL_STATUS = "skills.skillnet.install_status"
    SKILLS_SKILLNET_EVALUATE = "skills.skillnet.evaluate"
    SKILLS_CLAWHUB_GET_TOKEN = "skills.clawhub.get_token"
    SKILLS_CLAWHUB_SET_TOKEN = "skills.clawhub.set_token"
    SKILLS_CLAWHUB_SEARCH = "skills.clawhub.search"
    SKILLS_CLAWHUB_DOWNLOAD = "skills.clawhub.download"
    SKILLS_TEAMSKILLS_HUB_INFO = "skills.teamskillshub.info"
    SKILLS_TEAMSKILLS_HUB_INIT = "skills.teamskillshub.init"
    SKILLS_TEAMSKILLS_HUB_VALIDATE = "skills.teamskillshub.validate"
    SKILLS_TEAMSKILLS_HUB_PACK = "skills.teamskillshub.pack"
    SKILLS_TEAMSKILLS_HUB_SEARCH = "skills.teamskillshub.search"
    SKILLS_SWARMSKILLS_HUB_RECOMMEND = "skills.swarmskillshub.recommend"
    SKILLS_TEAMSKILLS_HUB_INSTALL = "skills.teamskillshub.install"
    SKILLS_TEAMSKILLS_HUB_PUBLISH = "skills.teamskillshub.publish"
    SKILLS_TEAMSKILLS_HUB_DELETE = "skills.teamskillshub.delete"
    SKILLS_SWARMSKILLS_HUB_DETAIL = "skills.swarmskillshub.detail"
    SKILLS_RETRIEVAL_STATUS = "skills.retrieval.status"
    SKILLS_RETRIEVAL_INDEX_BUILD = "skills.retrieval.index_build"
    SKILLS_RETRIEVAL_INDEX_CANCEL = "skills.retrieval.index_cancel"
    SKILLS_RETRIEVAL_SEARCH = "skills.retrieval.search"
    SKILLS_RETRIEVAL_TREE = "skills.retrieval.tree"
    SKILLS_EVOLUTION_STATUS = "skills.evolution.status"
    SKILLS_EVOLUTION_GET = "skills.evolution.get"
    SKILLS_EVOLUTION_SAVE = "skills.evolution.save"

    # Skill Graph Web panel transport. The implementation is provided by
    # agent-core Symphony, while the public transport remains skill-domain API.
    SKILLS_GRAPH_BUILD = "skills.graph.build"
    SKILLS_GRAPH_STATUS = "skills.graph.status"
    SKILLS_GRAPH_GET = "skills.graph.get"
    SKILLS_GRAPH_CANCEL = "skills.graph.cancel"
    SKILLS_EXPERIENCE_LIST = "skills.experience.list"
    SKILLS_EXPERIENCE_REQUEST = "skills.experience.request"

    # Task (session) assets: named files referenceable with @name in the chat box.
    SESSION_ASSETS_LIST = "session.assets.list"
    SESSION_ASSETS_REGISTER = "session.assets.register"
    SESSION_ASSETS_RENAME = "session.assets.rename"

    # 技能同步（Server / Client 分离部署）。外部入口为 HTTP /skill-sync/*
    # （Bearer token 鉴权）。WS 侧仅保留 reload：web 进程 HTTP apply 落盘后的
    # 进程间通知（参数仅 applied 名称列表，纯 JSON）；diff / package / apply
    # 不注册 WS 路由（经 WS 调用会绕过 token 鉴权，且 package 泄漏临时目录、
    # apply 的 zip_bytes 无法过 JSON 序列化，均不可用）。
    SKILL_SYNC_DIFF = "skills.sync.diff"
    SKILL_SYNC_PACKAGE = "skills.sync.package"
    SKILL_SYNC_APPLY = "skills.sync.apply"
    SKILL_SYNC_RELOAD = "skills.sync.reload"

    # 轨迹读取：web 轨迹面板经 E2A 代理到 AgentServer 执行。
    TRAJECTORY_SUBJECTS_LIST = "trajectory.subjects.list"
    TRAJECTORY_STREAM_FRAMES_GET = "trajectory.stream_frames.get"
    TRAJECTORY_SEQUENCES_GET = "trajectory.sequences.get"
    TRAJECTORY_CHECKPOINTS_GET = "trajectory.checkpoints.get"
    TRAJECTORY_USAGE_GET = "trajectory.usage.get"
    TRAJECTORY_SUBJECT_GET = "trajectory.subject.get"
    TRAJECTORY_RAW_GET = "trajectory.raw.get"
    TRAJECTORY_ARCHIVE_OPEN = "trajectory.archive.open"
    TRAJECTORY_BLOB_READ = "trajectory.blob.read"
    TRAJECTORY_BLOB_CLOSE = "trajectory.blob.close"

    # 主动推荐任务调度（cron / hook 触发）。事件名见 PROACTIVE_RECOMMENDATION。
    RECOMMENDATION = "recommendation.job"

    PERSONAL_CONTEXT_RUNTIME_STATUS = "personal_context.runtime.status"
    PERSONAL_CONTEXT_RUNTIME_START_COLLECTION = (
        "personal_context.runtime.start_collection"
    )
    PERSONAL_CONTEXT_RUNTIME_STOP_COLLECTION = (
        "personal_context.runtime.stop_collection"
    )
    PERSONAL_CONTEXT_RUNTIME_START_AGENT_USE = (
        "personal_context.runtime.start_agent_use"
    )
    PERSONAL_CONTEXT_RUNTIME_STOP_AGENT_USE = "personal_context.runtime.stop_agent_use"
    PERSONAL_CONTEXT_RUNTIME_SET_MASTER_ENABLED = (
        "personal_context.runtime.set_master_enabled"
    )
    PERSONAL_CONTEXT_RUNTIME_GET_CONFIG = "personal_context.runtime.get_config"
    PERSONAL_CONTEXT_RUNTIME_PATCH_CONFIG = "personal_context.runtime.patch_config"
    PERSONAL_CONTEXT_RUNTIME_SELECT_MODEL = "personal_context.runtime.select_model"
    PERSONAL_CONTEXT_FETCH_LIST_SERVICES = "personal_context.fetch.list_services"
    PERSONAL_CONTEXT_FETCH_CREATE_SERVICE = "personal_context.fetch.create_service"
    PERSONAL_CONTEXT_FETCH_DELETE_SERVICE = "personal_context.fetch.delete_service"
    PERSONAL_CONTEXT_FETCH_PATCH_SERVICE = "personal_context.fetch.patch_service"
    PERSONAL_CONTEXT_FETCH_START_SERVICE = "personal_context.fetch.start_service"
    PERSONAL_CONTEXT_FETCH_STOP_SERVICE = "personal_context.fetch.stop_service"
    PERSONAL_CONTEXT_FETCH_RUN_ALL = "personal_context.fetch.run_all"
    PERSONAL_CONTEXT_FETCH_RUN_ONE = "personal_context.fetch.run_one"
    PERSONAL_CONTEXT_FETCH_STOP_RUN = "personal_context.fetch.stop_run"
    PERSONAL_CONTEXT_FETCH_GET_RUN_STATUS = "personal_context.fetch.get_run_status"
    PERSONAL_CONTEXT_FETCH_GET_AUTHORIZATION_STATUS = (
        "personal_context.fetch.get_authorization_status"
    )
    PERSONAL_CONTEXT_FETCH_AUTHORIZE_PROVIDER = (
        "personal_context.fetch.authorize_provider"
    )
    PERSONAL_CONTEXT_CONTEXT_STREAM_GRAPH = "personal_context.context.stream_graph"
    PERSONAL_CONTEXT_CONTEXT_STREAM_TREE = "personal_context.context.stream_tree"
    PERSONAL_CONTEXT_CONTEXT_SEARCH_PAGES = "personal_context.context.search_pages"
    PERSONAL_CONTEXT_CONTEXT_GET_NODE = "personal_context.context.get_node"
    PERSONAL_CONTEXT_CONTEXT_GET_SOURCE = "personal_context.context.get_source"

    # Plugin management (reuses skills marketplace infrastructure)
    PLUGINS_LIST = "plugins.list"
    PLUGINS_INSTALL = "plugins.install"
    PLUGINS_UNINSTALL = "plugins.uninstall"
    PLUGINS_ENABLE = "plugins.enable"
    PLUGINS_DISABLE = "plugins.disable"
    PLUGINS_RELOAD = "plugins.reload"

    EXTENSIONS_LIST = "extensions.list"
    EXTENSIONS_IMPORT = "extensions.import"
    EXTENSIONS_DELETE = "extensions.delete"
    EXTENSIONS_TOGGLE = "extensions.toggle"
    EXTENSIONS_V2_QUERY = "extensions.v2.query"
    EXTENSIONS_V2_CATALOG = "extensions.v2.catalog"
    EXTENSIONS_V2_SHOW = "extensions.v2.show"
    EXTENSIONS_V2_IMPORT = "extensions.v2.import"
    EXTENSIONS_V2_FILE_LIST = "extensions.v2.file.list"
    EXTENSIONS_V2_FILE_READ = "extensions.v2.file.read"
    EXTENSIONS_V2_INSTALL = "extensions.v2.install"
    EXTENSIONS_V2_UNINSTALL = "extensions.v2.uninstall"
    EXTENSIONS_V2_RELOAD = "extensions.v2.reload"
    EXTENSIONS_V2_SET_ENABLED = "extensions.v2.set_enabled"

    WEBUI_DISPATCH = "webui.dispatch"
    WEBUI_SETTINGS_CATALOG = "webui.settings.catalog"
    WEBUI_RESOURCE_READ = "webui.resource.read"
    WEBUI_CONNECTION_CLOSED = "webui.connection.closed"

    # Retired: no sender or handler remains. Kept only because the pinned
    # openjiuwen-e2a still declares it and local ReqMethod must stay a superset
    # (tests/unit_tests/common/test_local_req_method.py). Remove together with
    # the openjiuwen-e2a pin bump that drops it from the protocol.
    HUB_EXPERT_PACKAGES_CATALOG = "hub.expert_packages.catalog"

    # AgentGroup selection + agent_template / plugin package catalog RPCs.
    AGENT_GROUPS_LIST = "agent_groups.list"
    AGENT_GROUPS_SHOW = "agent_groups.show"
    AGENT_GROUPS_FILE_LIST = "agent_groups.file.list"
    AGENT_GROUPS_FILE_READ = "agent_groups.file.read"
    AGENT_GROUPS_CREATE = "agent_groups.create"
    AGENT_GROUPS_UPDATE = "agent_groups.update"
    AGENT_GROUPS_EXPORT_LOCAL = "agent_groups.export_local"
    AGENT_GROUPS_IMPORT_LOCAL = "agent_groups.import_local"
    AGENT_GROUPS_INSTALL = "agent_groups.install"
    AGENT_GROUPS_UNINSTALL = "agent_groups.uninstall"
    AGENT_TEMPLATES_LIST = "agent_templates.list"
    AGENT_TEMPLATES_SHOW = "agent_templates.show"
    AGENT_TEMPLATES_FILE_LIST = "agent_templates.file.list"
    AGENT_TEMPLATES_FILE_READ = "agent_templates.file.read"
    AGENT_TEMPLATES_CREATE = "agent_templates.create"
    AGENT_TEMPLATES_UPDATE = "agent_templates.update"
    AGENT_TEMPLATES_DELETE = "agent_templates.delete"
    AGENT_TEMPLATES_EXPORT_LOCAL = "agent_templates.export_local"
    AGENT_TEMPLATES_IMPORT_LOCAL = "agent_templates.import_local"
    AGENT_TEMPLATES_INSTALL = "agent_templates.install"
    AGENT_TEMPLATES_UNINSTALL = "agent_templates.uninstall"
    PLUGIN_PACKAGES_LIST = "plugin_packages.list"
    PLUGIN_PACKAGES_SHOW = "plugin_packages.show"
    PLUGIN_PACKAGES_CREATE = "plugin_packages.create"
    PLUGIN_PACKAGES_IMPORT_LOCAL = "plugin_packages.import_local"
    PLUGIN_PACKAGES_INSTALL = "plugin_packages.install"
    PLUGIN_PACKAGES_UNINSTALL = "plugin_packages.uninstall"
    PLUGIN_PACKAGES_UPDATE = "plugin_packages.update"

    HOOKS_LIST = "hooks.list"

    # 旧探活使用 health_check 命名空间。
    HEALTH_CHECK_GET_CONF = "health_check.get_conf"
    HEALTH_CHECK_SET_CONF = "health_check.set_conf"
    # Deprecated probe RPC aliases kept for clients upgrading across the rename.
    HEARTBEAT_GET_CONF = "heartbeat.get_conf"
    HEARTBEAT_SET_CONF = "heartbeat.set_conf"

    # Gateway -> AgentServer proxy for AgentServer-owned Heartbeat job operations.
    HEARTBEAT_JOB = "heartbeat.job"

    # 安全防护 permissions（与 Web ``register_method`` 同名，经 E2A → AgentServer 处理；owner_scopes 仅走 Web 直连）
    PERMISSIONS_TOOLS_GET = "permissions.tools.get"
    PERMISSIONS_TOOLS_SET = "permissions.tools.set"
    PERMISSIONS_TOOLS_UPDATE = "permissions.tools.update"
    PERMISSIONS_TOOLS_UPDATE_USER = "permissions.tools.update_user"
    PERMISSIONS_TOOLS_DELETE = "permissions.tools.delete"
    PERMISSIONS_RULES_GET = "permissions.rules.get"
    PERMISSIONS_RULES_CREATE = "permissions.rules.create"
    PERMISSIONS_RULES_UPDATE = "permissions.rules.update"
    PERMISSIONS_RULES_DELETE = "permissions.rules.delete"
    PERMISSIONS_APPROVAL_OVERRIDES_GET = "permissions.approval_overrides.get"
    PERMISSIONS_APPROVAL_OVERRIDES_DELETE = "permissions.approval_overrides.delete"
    PERMISSIONS_OWNER_SCOPES_GET = "permissions.owner_scopes.get"
    PERMISSIONS_OWNER_SCOPES_SET = "permissions.owner_scopes.set"
    PERMISSIONS_POLICY_GET = "permissions.policy.get"
    PERMISSIONS_POLICY_SET = "permissions.policy.set"

    MEMORY_FORBIDDEN_GET = "memory.forbidden.get"
    MEMORY_FORBIDDEN_SET = "memory.forbidden.set"

    # A4P 授权桥接（Web User Authorizer → AgentServer A4PServer）
    A4P_AUTHORIZATION_REPREPARE = "a4p.authorization.reprepare"
    A4P_AUTHORIZATION_COMPLETE = "a4p.authorization.complete"
    A4P_AUTHORIZATION_REJECT = "a4p.authorization.reject"
    A4P_AUTHORIZATION_PENDING = "a4p.authorization.pending"
    A4P_CONFIG_GET = "a4p.config.get"
    A4P_CONFIG_UPDATE = "a4p.config.update"

    CHANNEL_FEISHU_GET_CONF = "channel.feishu.get_conf"
    CHANNEL_FEISHU_SET_CONF = "channel.feishu.set_conf"

    CHANNEL_XIAOYI_GET_CONF = "channel.xiaoyi.get_conf"
    CHANNEL_XIAOYI_SET_CONF = "channel.xiaoyi.set_conf"

    CHANNEL_TELEGRAM_GET_CONF = "channel.telegram.get_conf"
    CHANNEL_TELEGRAM_SET_CONF = "channel.telegram.set_conf"
    CHANNEL_SLACK_GET_CONF = "channel.slack.get_conf"
    CHANNEL_SLACK_SET_CONF = "channel.slack.set_conf"
    CHANNEL_DINGTALK_GET_CONF = "channel.dingtalk.get_conf"
    CHANNEL_DINGTALK_SET_CONF = "channel.dingtalk.set_conf"

    CHANNEL_WHATSAPP_GET_CONF = "channel.whatsapp.get_conf"
    CHANNEL_WHATSAPP_SET_CONF = "channel.whatsapp.set_conf"
    CHANNEL_WECHAT_GET_CONF = "channel.wechat.get_conf"
    CHANNEL_WECHAT_SET_CONF = "channel.wechat.set_conf"
    CHANNEL_WECHAT_GET_LOGIN_UI = "channel.wechat.get_login_ui"
    CHANNEL_WECHAT_UNBIND = "channel.wechat.unbind"

    UPDATER_GET_STATUS = "updater.get_status"
    UPDATER_CHECK = "updater.check"
    UPDATER_DOWNLOAD = "updater.download"
    UPDATER_GET_CONF = "updater.get_conf"
    UPDATER_SET_CONF = "updater.set_conf"

    TEAM_SNAPSHOT = "team.snapshot"
    TEAM_HISTORY_GET = "team.history.get"
    TEAM_MEMBERS_GET = "team.members.get"
    TEAM_MQ_PUBLISH = "team.mq.publish"
    TEAM_LIST = "team.list"
    TEAM_CREATE = "team.create"
    TEAM_GET = "team.get"
    TEAM_STOP = "team.stop"
    TEAM_MEMBER_JOIN = "team.member.join"
    TEAM_MEMBER_LEAVE = "team.member.leave"
    TEAM_MEMBERS_LIST = "team.members.list"
    TEAM_QUOTA_GET = "team.quota.get"
    ORG_SNAPSHOT = "org.snapshot"
    ORG_EXPERT_TEAMS_ADD = "org.expert_teams.add"

    # Harness package management
    HARNESS_PACKAGES_GET = "harness.packages.get"
    HARNESS_PACKAGES_SCAN = "harness.packages.scan"
    HARNESS_PACKAGES_ACTIVATE = "harness.packages.activate"
    HARNESS_PACKAGES_DEACTIVATE = "harness.packages.deactivate"
    HARNESS_PACKAGES_DELETE = "harness.packages.delete"
    HARNESS_PACKAGES_IMPORT = "harness.packages.import"
    HARNESS_PACKAGES_EXPORT = "harness.packages.export"

    # RSI 优化平台（web → gateway → agentserver 全链路）
    RSI_DATASET_VALIDATE = "rsi.dataset.validate"
    RSI_TASK_CREATE = "rsi.task.create"
    RSI_TASK_LIST = "rsi.task.list"
    RSI_TASK_GET = "rsi.task.get"
    RSI_TASK_DELETE = "rsi.task.delete"
    RSI_TRAINING_START = "rsi.training.start"
    RSI_TRAINING_PAUSE = "rsi.training.pause"
    RSI_TRAINING_RESUME = "rsi.training.resume"
    RSI_TRAINING_TERMINATE = "rsi.training.terminate"
    RSI_REPORT_GET = "rsi.report.get"
    RSI_USAGE_GET = "rsi.usage.get"
    RSI_ARTIFACT_DOWNLOAD = "rsi.artifact.download"
    RSI_ARTIFACT_FILES_LIST = "rsi.artifact.files.list"
    RSI_ARTIFACT_FILES_GET = "rsi.artifact.files.get"
    RSI_TREE_GET = "rsi.tree.get"
    RSI_HARNESS_INSTALL = "rsi.harness.install"
    RSI_HARNESS_VERSIONS_LIST = "rsi.harness.versions.list"
    RSI_HARNESS_ROLLBACK = "rsi.harness.rollback"

    # Trajectory diagnosis: the Gateway proxies these to the Worker-hosted service
    DIAGNOSIS_RUN = "diagnosis.run"
    DIAGNOSIS_LIST = "diagnosis.list"
    DIAGNOSIS_GET = "diagnosis.get"
    DIAGNOSIS_CANCEL = "diagnosis.cancel"
    DIAGNOSIS_DELETE = "diagnosis.delete"
    DIAGNOSIS_TTSE_TRIGGER = "diagnosis.ttse.trigger"

    # Schedule task management
    SCHEDULE_CHECK_CONFIG = "schedule.check_config"
    SCHEDULE_UPDATE_CONFIG = "schedule.update_config"
    SCHEDULE_CREATE = "schedule.create"
    SCHEDULE_RUN = "schedule.run"
    SCHEDULE_LIST = "schedule.list"
    SCHEDULE_STATUS = "schedule.status"
    SCHEDULE_LOGS = "schedule.logs"
    SCHEDULE_CANCEL = "schedule.cancel"
    SCHEDULE_DELETE = "schedule.delete"
    ISSUE_WATCH_ONCE = "issue.watch_once"
    ISSUE_STATE_LIST = "issue.state.list"
    ISSUE_DELETE = "issue.delete"
    ISSUE_MATRIX = "issue.matrix"

    # Host methods previously added to the protocol enum at import time.
    JIUWENMATE_FEISHU_INBOUND = "jiuwenmate.feishu.inbound"
    JIUWENMATE_DINGTALK_INBOUND = "jiuwenmate.dingtalk.inbound"
    JIUWENMATE_DINGTALK_BINDING_CHECK = "jiuwenmate.dingtalk.binding_check"
    JIUWENMATE_WELINK_INBOUND = "jiuwenmate.welink.inbound"
    JIUWENMATE_CONNECTION_ATTACH = "jiuwenmate.connection.attach"
    JIUWENMATE_COLLEAGUE_CONNECTIONS = "jiuwenmate.colleague.connections"
    JIUWENMATE_COLLEAGUE_REMOVE = "jiuwenmate.colleague.remove"
    JIUWENMATE_FEISHU_PREPARE = "jiuwenmate.feishu.prepare"
    JIUWENMATE_CHANNEL_CONFIG_SYNC = "jiuwenmate.channel_config.sync"
    JIUWENMATE_DELIVERY_ACK = "jiuwenmate.delivery.ack"
    JIUWENMATE_THINKING_NOTICE_ACK = "jiuwenmate.thinking_notice.ack"
    JIUWENMATE_GROUP_RESPONSE = "jiuwenmate.group.response"
    GROUP_EXECUTION_LIST = "group.execution.list"
    GROUP_EXECUTION_GET = "group.execution.get"
    GROUP_FILE_RENAME = "group.file.rename"
    GROUP_FILE_DELETE = "group.file.delete"
    GROUP_HISTORY_CLEAR = "group.history.clear"
    MODELS_REFRESH_STATUS = "models.refresh_status"
    VOICE_TASK_PENDING_INTERRUPT = "voice.task.pending_interrupt"
    VOICE_SESSION_RECEIPTS = "voice.session.receipts"
    JIUWENMATE_COLLEAGUE_ENSURE_DEFAULT = "jiuwenmate.colleague.ensure_default"
    JIUWENMATE_COLLEAGUE_LIST = "jiuwenmate.colleague.list"
    JIUWENMATE_COLLEAGUE_GET = "jiuwenmate.colleague.get"
    JIUWENMATE_COLLEAGUE_CREATE = "jiuwenmate.colleague.create"
    JIUWENMATE_COLLEAGUE_SETTINGS_GET = "jiuwenmate.colleague.settings.get"
    JIUWENMATE_COLLEAGUE_SETTINGS_UPDATE = "jiuwenmate.colleague.settings.update"
    JIUWENMATE_COLLEAGUE_PUBLISH = "jiuwenmate.colleague.publish"
    JIUWENMATE_COLLEAGUE_SET_ENABLED = "jiuwenmate.colleague.set_enabled"
    JIUWENMATE_COLLEAGUE_DELETE = "jiuwenmate.colleague.delete"
    JIUWENMATE_MODELS_LIST = "jiuwenmate.models.list"
    JIUWENMATE_CHAT_SEND = "jiuwenmate.chat.send"
    JIUWENMATE_CHAT_HISTORY = "jiuwenmate.chat.history"
    JIUWENMATE_ARTIFACT_LIST = "jiuwenmate.artifact.list"
    JIUWENMATE_REQUEST_GET = "jiuwenmate.request.get"
    JIUWENMATE_REQUEST_ABORT = "jiuwenmate.request.abort"
    JIUWENMATE_PERMISSION_DECIDE = "jiuwenmate.permission.decide"
    JIUWENMATE_SHARING_LIST = "jiuwenmate.sharing.list"
    JIUWENMATE_SHARING_DECIDE = "jiuwenmate.sharing.decide"
    JIUWENMATE_SHARING_REVOKE = "jiuwenmate.sharing.revoke"
    JIUWENMATE_CONVERSATION_LIST = "jiuwenmate.conversation.list"
    JIUWENMATE_CONVERSATION_RENAME = "jiuwenmate.conversation.rename"
    JIUWENMATE_CONVERSATION_PIN = "jiuwenmate.conversation.pin"
    JIUWENMATE_CONVERSATION_DELETE = "jiuwenmate.conversation.delete"
    JIUWENMATE_ACTIVITY_GET = "jiuwenmate.activity.get"
    JIUWENMATE_KNOWLEDGE_LIST = "jiuwenmate.knowledge.list"
    JIUWENMATE_SCHEDULE_LIST = "jiuwenmate.schedule.list"
    JIUWENMATE_SCHEDULE_CREATE = "jiuwenmate.schedule.create"
    JIUWENMATE_SCHEDULE_SET_ENABLED = "jiuwenmate.schedule.set_enabled"
    JIUWENMATE_SCHEDULE_DELETE = "jiuwenmate.schedule.delete"
    JIUWENMATE_SCHEDULE_UPDATE = "jiuwenmate.schedule.update"
    JIUWENMATE_SCHEDULE_RUN = "jiuwenmate.schedule.run"
    JIUWENMATE_SCHEDULE_HISTORY = "jiuwenmate.schedule.history"
    JIUWENMATE_CHANNEL_LIST = "jiuwenmate.channel.list"
    JIUWENMATE_CHANNEL_MESSAGES = "jiuwenmate.channel.messages"
    JIUWENMATE_CHANNEL_TRACE = "jiuwenmate.channel.trace"
    JIUWENMATE_WELINK_OFFICE_STATUS = "jiuwenmate.welink_office.status"
    JIUWENMATE_WELINK_OFFICE_CONNECT = "jiuwenmate.welink_office.connect"
    JIUWENMATE_WELINK_OFFICE_DISCONNECT = "jiuwenmate.welink_office.disconnect"
    JIUWENMATE_AGENT_MAIL_STATUS = "jiuwenmate.agent_mail.status"
    JIUWENMATE_AGENT_MAIL_AUTH_BEGIN = "jiuwenmate.agent_mail.auth.begin"
    JIUWENMATE_AGENT_MAIL_AUTH_POLL = "jiuwenmate.agent_mail.auth.poll"
    JIUWENMATE_AGENT_MAIL_AUTH_CANCEL = "jiuwenmate.agent_mail.auth.cancel"
    JIUWENMATE_AGENT_MAIL_DISCONNECT = "jiuwenmate.agent_mail.disconnect"
    JIUWENMATE_DINGTALK_AUTH_STATUS = "jiuwenmate.dingtalk_auth.status"
    JIUWENMATE_DINGTALK_AUTH_BEGIN = "jiuwenmate.dingtalk_auth.begin"
    JIUWENMATE_DINGTALK_AUTH_POLL = "jiuwenmate.dingtalk_auth.poll"
    JIUWENMATE_DINGTALK_AUTH_CANCEL = "jiuwenmate.dingtalk_auth.cancel"
    JIUWENMATE_DINGTALK_AUTH_DISCONNECT = "jiuwenmate.dingtalk_auth.disconnect"
    FILE_READ_UPLOAD_CHUNK = "file.read_upload_chunk"
    WORKSPACE_TREE = "workspace.tree"
    WORKSPACE_PREVIEW = "workspace.preview"
    WORKSPACE_USAGE = "workspace.usage"
    WORKSPACE_ENTRIES_DELETE = "workspace.entries.delete"
    WORKSPACE_DOWNLOAD = "workspace.download"
    WORKSPACE_QUOTA_POLICY_REFRESH = "workspace.quota_policy.refresh"
    SKILLS_SOURCE_PROVIDERS = "skills.source.providers"
    SKILLS_SOURCE_SEARCH = "skills.source.search"
    SKILLS_SOURCE_INSTALL = "skills.source.install"
    SKILLS_UPDATES_CHECK = "skills.updates.check"
    SKILLS_UPDATE = "skills.update"
    SKILLDEV_START = "skilldev.start"
    SKILLDEV_RESPOND = "skilldev.respond"
    SKILLDEV_STATUS = "skilldev.status"
    SKILLDEV_DOWNLOAD = "skilldev.download"
    SKILLDEV_CANCEL = "skilldev.cancel"
    SKILLDEV_FILE_LIST = "skilldev.file.list"
    SKILLDEV_FILE_READ = "skilldev.file.read"
    SESSION_ASSETS_REMOVE = "session.assets.remove"
    MCP_APP_LIST_TOOLS = "mcp_app.list_tools"
    MCP_APP_READ_RESOURCE = "mcp_app.read_resource"
    MCP_APP_CALL_TOOL = "mcp_app.call_tool"
    CLIENT_ATTACH = "client.attach"
    CLIENT_RENEW = "client.renew"
    CLIENT_LIST = "client.list"
    CLIENT_CONVERSATION_MESSAGES = "client.conversation.messages"
    CLIENT_CONVERSATIONS = "client.conversations"
    # Session default equipment (web): read/replace the global default MCP set
    # that fresh sessions inherit.
    SESSION_EQUIPMENT_DEFAULTS_GET = "session_equipment.defaults.get"
    SESSION_EQUIPMENT_DEFAULTS_SET = "session_equipment.defaults.set"


BACKGROUND_TASK_METHODS = frozenset({
    ReqMethod.BACKGROUND_TASK_LIST, ReqMethod.BACKGROUND_TASK_CANCEL,
    ReqMethod.BACKGROUND_TASK_REMOVE, ReqMethod.BACKGROUND_TASK_MOVE,
})


@dataclass
class Message(ProtocolMessage):
    """Shared message fields with the AgentServer-owned request method type."""

    req_method: ReqMethod | str | None = None


def _ensure_protocol_member(enum_cls: type[Enum], name: str, value: str) -> None:
    """Register a member of a protocol enum the pinned protocol package does not ship yet.

    ``openjiuwen-protocol`` owns the enum; 这里只为协议包尚未发布的成员开一个缺口，
    待协议包提供同名同值成员后本函数与调用一并删除。
    """
    existing = enum_cls.__members__.get(name)
    if existing is not None:
        if existing.value != value:
            raise RuntimeError(
                f"{enum_cls.__name__}.{name} is {existing.value!r}, expected {value!r}"
            )
        return
    if any(item.value == value for item in enum_cls):
        raise RuntimeError(f"{enum_cls.__name__} value {value!r} is already registered")
    # Enum exposes no public API for adding a member, so extending the pinned
    # protocol enum requires its internal registries. Keep those accesses here.
    member = object.__new__(enum_cls)
    member._name_ = name  # pylint: disable=protected-access
    member._value_ = value  # pylint: disable=protected-access
    type.__setattr__(enum_cls, name, member)
    enum_cls._member_map_[name] = member  # pylint: disable=protected-access
    enum_cls._value2member_map_[value] = member  # pylint: disable=protected-access
    enum_cls._member_names_.append(name)  # pylint: disable=protected-access


# Event compatibility remains shared with the Gateway.
_ensure_protocol_member(EventType, "CHAT_CLIENT_TOOL_REQUEST", "chat.client_tool_request")
_ensure_protocol_member(EventType, "CLIENT_ATTACHMENTS_CHANGED", "client.attachments_changed")

__all__ = [
    "PROMPT_SUGGESTION_READY_EVENT",
    "SESSION_REQUEST_COMPLETED_EVENT",
    "TEAM_ATTACH_ONLY_PARAM",
    "TOPIC_STARTERS_CONTROL_CHANGED_EVENT",
    "TOPIC_STARTERS_READY_EVENT",
    "EventType",
    "Message",
    "Mode",
    "ReqMethod",
]
