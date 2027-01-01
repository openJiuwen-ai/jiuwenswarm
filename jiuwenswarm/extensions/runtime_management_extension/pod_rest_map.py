# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""E2A ``method`` → AgentServer REST（对照 ``docs/zh/Gateway-AgentServer-HTTP-REST组装.md``）。"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any, Mapping
from urllib.parse import quote, urljoin

from e2a.models import E2AEnvelope

API_PREFIX = "/api/v1"
DEFAULT_HTTP_PORT = 8766

_PATH_PLACEHOLDER = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*)\}")
_WRITE_VERBS = frozenset({"POST", "PUT", "PATCH", "DELETE"})

# Agent ``session.create`` 拒绝 params.session_id（恢复会话走 session.switch）。
# 与北向 ``bind_http_session`` / Web outbound 同约定：信封顶层 session_id 可进
# ``X-Session-Id``，但不得写入 REST body（路径也无 {session_id}）。
_METHODS_WITHOUT_PARAM_SESSION_ID = frozenset({"session.create"})

# method → (verb, path relative to /api/v1). 特殊 chat.* / history stream 在 assemble 里处理。
# 键同时覆盖本仓 ReqMethod 与 Agent HTTP ROUTES 若有字符串漂移的别名。
_ROUTE_ROWS: tuple[tuple[str, str, str], ...] = (
    ("media.persist", "POST", "/sessions/{session_id}/media"),
    ("media.discard", "DELETE", "/sessions/{session_id}/media"),
    # session.assets.remove 暂不提供 HTTP。 gateway中 DELETE 一条因协议枚举缺失不可达
    ("session.assets.list", "GET", "/sessions/{session_id}/assets"),
    ("session.assets.register", "POST", "/sessions/{session_id}/assets"),
    ("session.assets.rename", "PATCH", "/sessions/{session_id}/assets/{asset_id}"),
    ("document.persist", "POST", "/sessions/{session_id}/documents"),
    ("document.formats", "GET", "/documents/formats"),
    ("file.import_url", "POST", "/sessions/{session_id}/files/import"),
    ("file.upload_chunk", "POST", "/sessions/{session_id}/files/chunks"),
    ("file.download_verified_chunk", "POST", "/sessions/{session_id}/files/download"),
    ("file.read_upload_chunk", "GET", "/sessions/{session_id}/files/upload-content"),
    ("initialize", "POST", "/initialize"),
    ("session.list", "GET", "/sessions"),
    ("session.create", "POST", "/sessions"),
    ("session.get_metadata", "GET", "/sessions/{session_id}"),
    ("session.rename", "PATCH", "/sessions/{session_id}"),
    ("session.delete", "DELETE", "/sessions/{session_id}"),
    # 会话归档：与 Gateway mapped 北向路径对齐（勿用 /sessions/archived，
    # 会与 /sessions/{session_id} 抢路由）。
    ("session.archive", "POST", "/sessions/actions/archive"),
    ("session.unarchive", "POST", "/sessions/actions/unarchive"),
    ("session.archived.list", "GET", "/archived-sessions"),
    ("project.sessions.archive", "POST", "/projects/{project_id}/sessions/actions/archive"),
    (
        "project.sessions.delete_archived",
        "POST",
        "/projects/{project_id}/sessions/actions/delete-archived",
    ),
    # 同一条 PATCH /sessions/{id} 已经给重命名。置顶单独挂动作地址，
    # 避免两个方法抢同一个网址。
    ("session.pin", "POST", "/sessions/{session_id}/actions/pin"),
    ("session.switch", "POST", "/sessions/{session_id}/actions/switch"),
    # 企业版模型下拉持久化：与 Gateway southbound rest_map / 北向 mapped 对齐。
    ("session.selection.set", "POST", "/sessions/{session_id}/actions/selection"),
    ("recommendation.job", "POST", "/sessions/{session_id}/recommendation"),
    ("session.fork", "POST", "/sessions/{session_id}/actions/fork"),
    ("session.rewind", "POST", "/sessions/{session_id}/actions/rewind"),
    ("session.rewind_and_restore", "POST", "/sessions/{session_id}/actions/rewind-restore"),
    ("session.rewind_compact", "POST", "/sessions/{session_id}/actions/rewind-compact"),
    ("session.rewind_context", "POST", "/sessions/{session_id}/actions/rewind-context"),
    ("session.restore_files", "POST", "/sessions/{session_id}/actions/restore-files"),
    ("history.get", "GET", "/sessions/{session_id}/history"),
    ("history.list_turns", "GET", "/sessions/{session_id}/turns"),
    ("chat.interrupt", "POST", "/chat/{session_id}/actions/interrupt"),
    ("chat.steer", "POST", "/chat/{session_id}/actions/steer"),
    ("chat.steer.status", "POST", "/chat/{session_id}/actions/steer/status"),
    ("chat.user_answer", "POST", "/chat/{session_id}/actions/answer"),
    # SwarmFlow 人工轮回复：与 chat.user_answer 同平面进聊天适配（http_chat），
    # 缺这条会让企业版回复停在网关（空壳应答后 HttpMethodNotHandled），
    # 工作流节点的人工轮 future 等不到投递。
    ("chat.swarmflow_reply", "POST", "/chat/{session_id}/actions/swarmflow-reply"),
    ("command.session", "POST", "/sessions/{session_id}/commands"),
    ("command.compact", "POST", "/sessions/{session_id}/commands/compact"),
    ("command.compact_partial", "POST", "/sessions/{session_id}/commands/compact-partial"),
    ("command.compact.status", "GET", "/sessions/{session_id}/commands/compact/{operation_id}"),
    ("command.model", "POST", "/sessions/{session_id}/commands/model"),
    ("command.mcp", "POST", "/sessions/{session_id}/commands/mcp"),
    ("mcp.server.add", "POST", "/mcp/servers"),
    ("mcp.server.remove", "POST", "/mcp/servers/remove"),
    ("mcp.server.update", "POST", "/mcp/servers/update"),
    ("mcp.server.list", "GET", "/mcp/servers"),
    ("mcp.server.get", "GET", "/mcp/servers/{name}"),
    # 网页实际转发的是 mcp.list 这一套。用 POST 是为了保住布尔和字典，
    # 查询串会把它们变成字符串。
    ("mcp.list", "POST", "/mcp/actions/list"),
    ("mcp.show", "POST", "/mcp/actions/show"),
    ("mcp.install", "POST", "/mcp/actions/install"),
    ("mcp.uninstall", "POST", "/mcp/actions/uninstall"),
    ("mcp.connect", "POST", "/mcp/actions/connect"),
    ("mcp.wait_auth", "POST", "/mcp/actions/wait-auth"),
    ("mcp.cancel_connect", "POST", "/mcp/actions/cancel-connect"),
    ("mcp.disconnect", "POST", "/mcp/actions/disconnect"),
    ("mcp.register_custom", "POST", "/mcp/actions/register-custom"),
    ("mcp.delete_custom", "POST", "/mcp/actions/delete-custom"),
    ("mcp.import_local", "POST", "/mcp/actions/import-local"),
    ("mcp.save_credentials", "POST", "/mcp/actions/save-credentials"),
    # Enterprise connector square needs source_id from providers before mcp.list.
    ("mcp.sources.providers", "POST", "/mcp/actions/sources-providers"),
    ("command.sandbox", "POST", "/sessions/{session_id}/commands/sandbox"),
    ("command.btw", "POST", "/sessions/{session_id}/commands/btw"),
    ("command.add_dir", "POST", "/sessions/{session_id}/commands/add-dir"),
    ("command.chrome", "POST", "/sessions/{session_id}/commands/chrome"),
    ("command.context", "POST", "/sessions/{session_id}/commands/context"),
    ("command.recap", "POST", "/sessions/{session_id}/commands/recap"),
    ("command.diff", "POST", "/sessions/{session_id}/commands/diff"),
    ("command.simplify", "POST", "/sessions/{session_id}/commands/simplify"),
    ("command.resume", "POST", "/sessions/{session_id}/commands/resume"),
    ("command.workflows", "POST", "/sessions/{session_id}/commands/workflows"),
    ("command.goal", "POST", "/sessions/{session_id}/commands/goal"),
    ("command.status", "GET", "/sessions/{session_id}/commands/status"),
    ("background_task.list", "GET", "/sessions/{session_id}/background-tasks"),
    ("background_task.cancel", "POST", "/sessions/{session_id}/background-tasks/cancel"),
    ("background_task.remove", "POST", "/sessions/{session_id}/background-tasks/remove"),
    ("background_task.move_to_background", "POST", "/sessions/{session_id}/background-tasks/move"),
    ("agents.list", "GET", "/agents"),
    ("agents.create", "POST", "/agents"),
    ("agents.get", "GET", "/agents/{name}"),
    ("agents.update", "PUT", "/agents/{name}"),
    ("agents.delete", "DELETE", "/agents/{name}"),
    ("agents.enable", "POST", "/agents/{name}/actions/enable"),
    ("agents.disable", "POST", "/agents/{name}/actions/disable"),
    ("agents.tools.list", "GET", "/agents/{name}/tools"),
    ("agents.tools_list", "GET", "/agents/{name}/tools"),
    ("team.templates.list", "GET", "/teams/templates"),
    ("team.bindings.list", "GET", "/teams/bindings"),
    ("team.binding.create", "POST", "/teams/bindings"),
    ("team.binding.generate", "POST", "/teams/bindings/actions/generate"),
    ("team.session.bind", "POST", "/teams/{team_name}/sessions/{session_id}/bind"),
    ("team.snapshot", "GET", "/sessions/{session_id}/team/snapshot"),
    ("team.list", "GET", "/sessions/{session_id}/teams"),
    ("org.snapshot", "GET", "/sessions/{session_id}/organization/snapshot"),
    ("org.expert_teams.add", "POST", "/sessions/{session_id}/organization/expert-teams"),
    ("a4p.config.get", "GET", "/a4p/config"),
    ("a4p.config.update", "PUT", "/a4p/config"),
    ("a4p.authorization.pending", "GET", "/a4p/authorization/pending"),
    ("a4p.authorization.complete", "POST", "/a4p/authorization/actions/complete"),
    ("a4p.authorization.reject", "POST", "/a4p/authorization/actions/reject"),
    ("a4p.authorization.reprepare", "POST", "/a4p/authorization/actions/reprepare"),
    ("team.members.get", "GET", "/sessions/{session_id}/team/members"),
    ("team.history.get", "GET", "/sessions/{session_id}/team/history"),
    ("team.mq.publish", "POST", "/teams/mq/publish"),
    ("team.create", "POST", "/teams"),
    ("team.get", "GET", "/teams/current"),
    ("team.stop", "POST", "/teams/actions/stop"),
    ("team.member.join", "POST", "/teams/members/join"),
    ("team.member.leave", "POST", "/teams/members/leave"),
    ("team.members.list", "GET", "/teams/members"),
    ("team.quota.get", "GET", "/teams/quota"),
    ("team.delete", "DELETE", "/teams/{team_name}"),
    ("skills.list", "GET", "/skills"),
    ("skills.list_page", "GET", "/skills/query"),
    ("skills.installed", "GET", "/skills/installed"),
    ("skills.marketplace.list", "GET", "/skills/marketplace"),
    ("skills.marketplace.add", "POST", "/skills/marketplace"),
    ("skills.marketplace.remove", "DELETE", "/skills/marketplace/{name}"),
    ("skills.marketplace.toggle", "POST", "/skills/marketplace/{name}/actions/toggle"),
    ("skills.install", "POST", "/skills/install"),
    ("skills.import_local", "POST", "/skills/import-local"),
    ("skills.import_upload", "POST", "/skills/actions/import-upload"),
    ("skills.online.search", "POST", "/skills/online-search"),
    ("skills.online_search.search", "POST", "/skills/online-search"),
    ("skills.retrieval.status", "GET", "/skills/retrieval/status"),
    ("skills.retrieval.index_build", "POST", "/skills/retrieval/index-build"),
    ("skills.retrieval.index_cancel", "POST", "/skills/retrieval/index-cancel"),
    ("skills.retrieval.search", "GET", "/skills/retrieval/search"),
    ("skills.retrieval.tree", "GET", "/skills/retrieval/tree"),
    ("skills.evolution.get", "GET", "/skills/evolution"),
    ("skills.evolution.save", "PUT", "/skills/evolution"),
    ("skills.evolution.status", "GET", "/skills/{name}/evolution/status"),
    ("skills.evolution.archives", "GET", "/skills/evolution/archives"),
    ("skills.evolution.rollback", "POST", "/skills/evolution/actions/rollback"),
    ("skills.evolution.rebuild", "POST", "/skills/evolution/actions/rebuild"),
    ("skills.clawhub.get_token", "GET", "/skills/clawhub/token"),
    ("skills.clawhub.set_token", "PUT", "/skills/clawhub/token"),
    ("skills.clawhub.search", "GET", "/skills/clawhub/search"),
    ("skills.clawhub.download", "POST", "/skills/clawhub/actions/download"),
    ("skills.skillnet.search", "GET", "/skills/skillnet/search"),
    ("skills.skillnet.install", "POST", "/skills/skillnet/install"),
    ("skills.skillnet.install_status", "GET", "/skills/skillnet/install-status"),
    ("skills.skillnet.evaluate", "POST", "/skills/skillnet/actions/evaluate"),
    ("skills.teamskillshub.info", "GET", "/skills/teamskillshub/info"),
    ("skills.teamskillshub.search", "GET", "/skills/teamskillshub/search"),
    ("skills.teamskillshub.install", "POST", "/skills/teamskillshub/install"),
    ("skills.teamskillshub.init", "POST", "/skills/teamskillshub/actions/init"),
    ("skills.teamskillshub.validate", "POST", "/skills/teamskillshub/actions/validate"),
    ("skills.teamskillshub.pack", "POST", "/skills/teamskillshub/actions/pack"),
    ("skills.teamskillshub.publish", "POST", "/skills/teamskillshub/actions/publish"),
    ("skills.teamskillshub.delete", "POST", "/skills/teamskillshub/actions/delete"),
    ("skills.source.providers", "GET", "/skills/sources"),
    ("skills.source.search", "GET", "/skills/sources/search"),
    ("skills.source.install", "POST", "/skills/sources/install"),
    ("skills.updates.check", "GET", "/skills/updates"),
    ("skills.update", "POST", "/skills/actions/update"),
    ("skills.files.list", "GET", "/skills/{name}/files"),
    ("skills.files.get", "GET", "/skills/{name}/files/content"),
    ("skills.versions.list", "GET", "/skills/{name}/versions"),
    ("skills.get", "GET", "/skills/{name}"),
    ("skills.uninstall", "DELETE", "/skills/{name}"),
    ("skills.uninstall_batch", "POST", "/skills/actions/uninstall-batch"),
    ("skills.toggle", "POST", "/skills/{name}/actions/toggle"),
    ("extensions.list", "GET", "/extensions"),
    ("extensions.import", "POST", "/extensions"),
    ("extensions.delete", "DELETE", "/extensions/{name}"),
    ("extensions.toggle", "POST", "/extensions/{name}/actions/toggle"),
    ("hooks.list", "GET", "/hooks"),
    ("plugins.list", "GET", "/plugins"),
    ("plugins.install", "POST", "/plugins/install"),
    ("plugins.reload", "POST", "/plugins/actions/reload"),
    ("plugins.uninstall", "DELETE", "/plugins/{name}"),
    ("plugins.enable", "POST", "/plugins/{name}/actions/enable"),
    ("plugins.disable", "POST", "/plugins/{name}/actions/disable"),
    # 统一资产导入导出：包体经 /file-api/assets/upload-temp 上传、
    # /file-api/download 短效链接下载，此处只登记控制面 RPC。
    # assets.stage_local 有意不声明：桌面本机路径暂存为 WS 专用入口，
    # 不向 HTTP 北向暴露「按服务端任意路径复制 .zip」能力。前提有运行时
    # 校验兜底：前端 stageLocalAssetPackage 发请求前检查传输方式，http
    # 传输直接按 ASSET_UPLOAD_FAILED 契约码拒绝（见 features/assetTransfer）。
    ("assets.export", "POST", "/assets/export"),
    ("assets.import", "POST", "/assets/import"),
    ("assets.stage_url", "POST", "/assets/actions/stage-url"),
    # v0.2.11 发布说明公示的别名方法名：与 assets.export 同契约，但路径按别名
    # 单独声明，路由层保留 agent_templates./agent_groups. 的方法名，不折回
    # assets.export，否则 REST 客户端按别名调用会落到 HttpMethodNotHandled。
    ("agent_templates.export_local", "POST", "/agent-templates/export-local"),
    ("agent_groups.export_local", "POST", "/agent-groups/export-local"),
    ("schedule.check_config", "GET", "/schedule/config"),
    ("schedule.update_config", "PATCH", "/schedule/config"),
    ("schedule.list", "GET", "/schedule/tasks"),
    ("schedule.create", "POST", "/schedule/tasks"),
    ("schedule.run", "POST", "/schedule/tasks/actions/run"),
    ("schedule.status", "GET", "/schedule/tasks/{task_id}"),
    ("schedule.logs", "GET", "/schedule/tasks/{task_id}/logs"),
    ("schedule.cancel", "POST", "/schedule/tasks/{task_id}/actions/cancel"),
    ("schedule.delete", "DELETE", "/schedule/tasks/{task_id}"),
    ("issue.watch_once", "POST", "/issues/actions/watch-once"),
    ("issue.state_list", "GET", "/issues/states"),
    ("issue.state.list", "GET", "/issues/states"),
    ("issue.matrix", "POST", "/issues/actions/matrix"),
    ("issue.delete", "DELETE", "/issues/{issue_id}"),
    ("harness.packages.get", "GET", "/harness/packages"),
    ("harness.packages.scan", "POST", "/harness/packages/scan"),
    ("harness.packages.activate", "POST", "/harness/packages/{name}/actions/activate"),
    ("harness.packages.deactivate", "POST", "/harness/packages/{name}/actions/deactivate"),
    ("harness.packages.delete", "DELETE", "/harness/packages/{name}"),
    ("permissions.enabled.get", "GET", "/permissions/enabled"),
    ("permissions.enabled.set", "PUT", "/permissions/enabled"),
    ("permissions.tools.get", "GET", "/permissions/tools"),
    ("permissions.tools.list", "GET", "/permissions/tools/list"),
    ("permissions.tools.set", "PUT", "/permissions/tools"),
    ("permissions.tools.update", "PATCH", "/permissions/tools"),
    ("permissions.tools.delete", "DELETE", "/permissions/tools/{rule_id}"),
    ("permissions.rules.get", "GET", "/permissions/rules"),
    ("permissions.rules.create", "POST", "/permissions/rules"),
    ("permissions.rules.update", "PATCH", "/permissions/rules/{rule_id}"),
    ("permissions.rules.delete", "DELETE", "/permissions/rules/{rule_id}"),
    ("permissions.policy.get", "GET", "/permissions/policy"),
    ("permissions.policy.set", "PUT", "/permissions/policy"),
    ("permissions.approval_overrides.get", "GET", "/permissions/approval-overrides"),
    ("permissions.approval_overrides.delete", "DELETE", "/permissions/approval-overrides/{override_id}"),
    ("permissions.file_guard.workspace.rw_enabled.get", "GET", "/permissions/file-guard/workspace"),
    ("permissions.file_guard.workspace.rw_enabled.set", "PUT", "/permissions/file-guard/workspace"),
    ("permissions.file_guard.workspace.access.get", "GET", "/permissions/file-guard/workspace/access"),
    ("permissions.file_guard.workspace.access.set", "PUT", "/permissions/file-guard/workspace/access"),
    ("config.cache_clear", "POST", "/config/actions/cache-clear"),
    ("agent.reload_config", "POST", "/config/actions/agent-reload"),
    ("sync_agents_configs", "POST", "/config/actions/sync-agents"),
    ("agent.prewarm_sync", "POST", "/config/actions/prewarm-sync"),
    ("agent.prewarm.sync", "POST", "/config/actions/prewarm-sync"),
    ("im.hosting.status", "GET", "/im/hosting/status"),
    ("im.hosting.discover", "GET", "/im/hosting/discover"),
    ("im.hosting.targets.list", "GET", "/im/hosting/targets"),
    ("im.hosting.targets.add", "POST", "/im/hosting/targets"),
    ("im.hosting.targets.patch", "PATCH", "/im/hosting/targets/{id}"),
    ("im.hosting.targets.delete", "DELETE", "/im/hosting/targets/{id}"),
    ("im.hosting.policy.get", "GET", "/im/hosting/policy"),
    ("im.hosting.policy.patch", "PATCH", "/im/hosting/policy"),
    ("im.hosting.poll_now", "POST", "/im/hosting/actions/poll-now"),
    ("im.hosting.history", "GET", "/im/hosting/targets/{id}/history"),
    ("im.hosting.login.start", "POST", "/im/hosting/login/start"),
    ("im.hosting.login.status", "GET", "/im/hosting/login/status"),
    ("browser.runtime_restart", "POST", "/runtime/browser/actions/restart"),
    ("proactive.tick", "POST", "/proactive/actions/tick"),
    ("proactive.feedback", "POST", "/proactive/actions/feedback"),
    ("swarmflow.pause", "POST", "/sessions/{session_id}/swarmflow/actions/pause"),
    ("swarmflow.resume", "POST", "/sessions/{session_id}/swarmflow/actions/resume"),
    ("swarmflow.stop", "POST", "/sessions/{session_id}/swarmflow/actions/stop"),
    ("acp.tool_response", "POST", "/acp/tool-responses"),
    ("symphony.plan", "POST", "/symphony/actions/plan"),
    ("symphony.build_score", "POST", "/symphony/actions/build-score"),
    ("symphony.pause_build", "POST", "/symphony/actions/pause-build"),
    ("symphony.score_status", "GET", "/symphony/score-status"),
    ("symphony.graph", "GET", "/symphony/graph"),
    ("channel.feishu.get_conf", "GET", "/channels/feishu/config"),
    ("channel.feishu.set_conf", "PUT", "/channels/feishu/config"),
    ("channel.xiaoyi.get_conf", "GET", "/channels/xiaoyi/config"),
    ("channel.xiaoyi.set_conf", "PUT", "/channels/xiaoyi/config"),
    ("channel.telegram.get_conf", "GET", "/channels/telegram/config"),
    ("channel.telegram.set_conf", "PUT", "/channels/telegram/config"),
    ("channel.slack.get_conf", "GET", "/channels/slack/config"),
    ("channel.slack.set_conf", "PUT", "/channels/slack/config"),
    ("channel.dingtalk.get_conf", "GET", "/channels/dingtalk/config"),
    ("channel.dingtalk.set_conf", "PUT", "/channels/dingtalk/config"),
    ("channel.whatsapp.get_conf", "GET", "/channels/whatsapp/config"),
    ("channel.whatsapp.set_conf", "PUT", "/channels/whatsapp/config"),
    ("channel.wechat.get_conf", "GET", "/channels/wechat/config"),
    ("channel.wechat.set_conf", "PUT", "/channels/wechat/config"),
    ("channel.wechat.get_login_ui", "GET", "/channels/wechat/login-ui"),
    ("channel.wechat.unbind", "POST", "/channels/wechat/actions/unbind"),
    ("updater.get_status", "GET", "/updater/status"),
    ("updater.check", "POST", "/updater/actions/check"),
    ("updater.download", "POST", "/updater/actions/download"),
    ("updater.get_conf", "GET", "/updater/config"),
    ("updater.set_conf", "PUT", "/updater/config"),
    ("heartbeat.get_conf", "GET", "/heartbeat/config"),
    ("heartbeat.set_conf", "PUT", "/heartbeat/config"),
    ("workspace.tree", "GET", "/workspace/tree"),
    ("workspace.usage", "GET", "/workspace/usage"),
    ("workspace.entries.delete", "DELETE", "/workspace/entries"),
    ("workspace.preview", "GET", "/workspace/preview"),
    ("workspace.download", "GET", "/workspace/download"),
    ("workspace.quota_policy.refresh", "POST", "/workspace/quota-policies/refresh"),
    # 项目数据在 AgentServer 的 ProjectAdapter 里。路径与北向 Gateway 路由一致。
    # 固定路径要排在 {project_id} 前面，避免被路径参数抢走。
    ("project.list", "GET", "/projects"),
    ("project.pinned_sessions", "GET", "/projects/pinned-sessions"),
    ("project.create", "POST", "/projects"),
    ("project.restore", "POST", "/projects/actions/restore"),
    # 固定动作地址要排在 {project_id} 前面。核对项目不改名单，只读当前租户目录。
    ("project.cron.resolve_binding", "POST", "/projects/actions/resolve-cron-binding"),
    ("project.info", "GET", "/projects/{project_id}"),
    ("project.get_sessions", "GET", "/projects/{project_id}/sessions"),
    ("project.get_cron_sessions", "GET", "/projects/{project_id}/cron-sessions"),
    ("project.rename", "PATCH", "/projects/{project_id}"),
    ("project.pin", "POST", "/projects/{project_id}/actions/pin"),
    ("project.remove", "DELETE", "/projects/{project_id}"),
    # 定时任务准入：单项目快照。Gateway 后台 events/inventory 轮询走
    # /projects/actions/lifecycle（见 _lookup_route / declared_http_routes），
    # 不能塞进本行，否则 REST_ROUTES 同 method 只能留一条。
    ("project.lifecycle", "POST", "/projects/{project_id}/lifecycle"),
    # Gateway 把 cron 工具结果 / 立即执行 run_id / 任务快照回传 Agent（runtime HTTP）。
    ("cron.command.ack", "POST", "/cron/command-ack"),
    ("cron.run_now.ack", "POST", "/cron/run-now-ack"),
    ("cron.jobs.sync", "POST", "/cron/jobs-sync"),
    # 删除定时任务时级联清执行会话。个人版走 WebSocket，企业版 Gateway→Pod 走 HTTP。
    ("cron.sessions.delete", "DELETE", "/cron/{cron_id}/sessions"),
    # 语言配置在 AgentServer 的 ConfigAdapter。个人版 WebSocket 客户端仍由 Gateway 本地读写。
    ("locale.get_conf", "GET", "/locale"),
    ("locale.set_conf", "PUT", "/locale"),
)

REST_ROUTES: dict[str, tuple[str, str]] = {method: (verb, path) for method, verb, path in _ROUTE_ROWS}
REST_ROUTES["video.conversation.append"] = ("POST", "/sessions/{session_id}/video/conversation/events")


class RestAssemblyError(ValueError):
    """REST 路径无法从信封拼出（缺 method / 缺路径占位符）。"""


class HttpMethodNotHandled(RestAssemblyError):
    """这个方法没有专用 HTTP 网址，Gateway 不再改走 /rpc。"""


@dataclass(frozen=True)
class AssembledRestRequest:
    verb: str
    url: str
    headers: dict[str, str]
    json_body: dict[str, Any] | None
    query: dict[str, str] | None
    used_rpc_fallback: bool


def normalize_agent_http_base(uri: str) -> str:
    """``http://host:8766`` 或已带 ``/api/v1`` → API 根（无末尾 /）。"""
    raw = (uri or "").strip().rstrip("/")
    if not raw:
        raise RestAssemblyError("AgentServer HTTP URL 为空")
    if raw.endswith(API_PREFIX):
        return raw
    return raw + API_PREFIX


def identity_headers(envelope: E2AEnvelope, *, accept: str) -> dict[str, str]:
    """组装 REST 身份头。

    REST body 只含业务 ``params``，不含整封 E2A；因此顶层 ``user_id`` 与
    ``channel_context.routing``（``group_id`` / ``bot_id`` / ``gateway_id``）
    必须经 ``X-*`` 头传到 Agent，由 Agent HTTP 入口重建。

    Web 逻辑路由同理：``channel_context.app_id`` / ``agent_ref`` 经
    ``X-App-Id`` / ``X-Agent-Ref-Mode`` / ``X-Agent-Ref-Id`` 透传（A4P 授权
    依赖它们与发单路由对齐）。键存在时即使值为空也发送，以便区分
    「显式省略维度」与「缺失后填 default」。

    企业租户顶层字段同理：``service_id`` / ``agent_id`` / ``workspace_key``
    （Gateway ``apply_invoke_ids_to_envelope`` 写入）经
    ``X-Service-Id`` / ``X-Agent-Id`` / ``X-Workspace-Key`` 透传。

    ``channel_context.ext`` 是白名单过滤后的请求级扩展字段，经内部
    ``X-Jiuwenswarm-Request-Ext`` 传输；该头不承担鉴权。

    定时任务字段与 WebSocket 路径对齐：WS 把整份 ``channel_context`` 当作
    ``AgentRequest.metadata``；HTTP body 只有 ``params``，因此：
    - ``channel_context.targets`` → ``X-Cron-Targets`` → ``metadata["targets"]``
    - ``channel_context.cron`` → ``X-Cron-Meta`` → ``metadata["cron"]``
    Agent 侧用同一套 ``metadata.get("cron")`` 识别无人值守执行（与个人版一致）。

    模板引用 ``channel_context.agent_identity`` 中只透传 ``runtime_template_id`` /
    ``agent_template_id``（``X-Runtime-Template-Id`` / ``X-Agent-Template-Id``），
    且仅企业版透传（个人版请求即使携带也不下发）。``agent_name`` 不属于身份链路。

    企业版另附 ``X-Jiuwenswarm-Expert-Packages``。值按这只 bot 的专家包模板展开，
    不用 ``channel_context`` 里客户端自带的字段。

    ``gateway_id`` 仅透传保留；Agent 业务（如企业配置 ``RoutingContext``）当前不消费。
    """
    from jiuwenswarm.common.request_ext import (
        INTERNAL_HEADER_NAME,
        METADATA_KEY,
        encode_internal_header,
    )
    from agent_gateway.common.request_identity import read_agent_identity
    from jiuwenswarm.common.request_identity import web_routing_identity

    headers = {
        "X-Request-Id": str(envelope.request_id or ""),
        "X-Channel-Id": str(envelope.channel or "web"),
        "Accept": accept,
    }
    session_id = envelope.session_id or (envelope.params or {}).get("session_id")
    if session_id:
        headers["X-Session-Id"] = str(session_id)
    identity = web_routing_identity(
        envelope.channel_context if isinstance(envelope.channel_context, dict) else None
    )
    user_id = envelope.user_id or identity.get("user_id")
    if user_id:
        headers["X-User-Id"] = str(user_id)
    for field, header_name in (
        ("group_id", "X-Group-Id"),
        ("bot_id", "X-Bot-Id"),
        ("gateway_id", "X-Gateway-Id"),
    ):
        value = identity.get(field)
        if value:
            headers[header_name] = value
    for attr, header_name in (
        ("service_id", "X-Service-Id"),
        ("agent_id", "X-Agent-Id"),
        ("workspace_key", "X-Workspace-Key"),
    ):
        value = getattr(envelope, attr, None)
        text = str(value).strip() if value is not None else ""
        if text:
            headers[header_name] = text
    channel_context = (
        envelope.channel_context if isinstance(envelope.channel_context, dict) else {}
    )
    if "app_id" in channel_context:
        headers["X-App-Id"] = str(channel_context.get("app_id") or "")
    agent_ref = channel_context.get("agent_ref")
    if isinstance(agent_ref, dict) and ("mode" in agent_ref or "id" in agent_ref):
        headers["X-Agent-Ref-Mode"] = str(agent_ref.get("mode") or "")
        headers["X-Agent-Ref-Id"] = str(agent_ref.get("id") or "")
    ws_id = str(channel_context.get("ws_id") or "").strip()
    if ws_id:
        headers["X-Ws-Id"] = ws_id
    cron_targets = str(channel_context.get("targets") or "").strip()
    if cron_targets:
        headers["X-Cron-Targets"] = cron_targets
    cron_meta = channel_context.get("cron")
    if isinstance(cron_meta, dict) and cron_meta:
        headers["X-Cron-Meta"] = json.dumps(
            cron_meta, ensure_ascii=True, separators=(",", ":"),
        )
    # 模板引用只透传模板 id，且仅企业版透传：个人版请求即使 channel_context
    # 携带 agent_identity 也不下发。``X-Agent-Id`` 已被路由层 Agent id 占用，
    # 模板 id 用独立的 ``X-Runtime-Template-Id`` / ``X-Agent-Template-Id`` 头。
    from agent_gateway.enterprise.edition import is_enterprise

    if is_enterprise():
        template_identity = read_agent_identity(channel_context)
        for field, header_name in (
            ("runtime_template_id", "X-Runtime-Template-Id"),
            ("agent_template_id", "X-Agent-Template-Id"),
        ):
            value = template_identity.get(field)
            if value:
                headers[header_name] = value
    encoded_ext = encode_internal_header(channel_context.get(METADATA_KEY))
    if encoded_ext:
        headers[INTERNAL_HEADER_NAME] = encoded_ext
    _attach_expert_packages_header(headers)
    return headers


def _attach_expert_packages_header(headers: dict[str, str]) -> None:
    """企业版写入刚绑定的名单。未绑定时按空名单发送。"""
    from agent_gateway.enterprise.edition import is_enterprise

    if not is_enterprise():
        return
    from agent_gateway.enterprise.capabilities.experts.allowlist import (
        attach_expert_packages_header,
    )

    attach_expert_packages_header(headers)


def method_has_http_handler(method: str) -> bool:
    """Agent 的 HTTP 处理表或聊天适配里有这个方法时，才使用专用网址。"""
    from jiuwenswarm.common.schema.message import ReqMethod
    from jiuwenswarm.server.dispatch import HANDLERS
    from jiuwenswarm.server.http_chat import is_http_chat_method

    try:
        req_method = ReqMethod(method)
    except ValueError:
        return False
    return is_http_chat_method(req_method) or req_method in HANDLERS


# Gateway lifecycle_handlers 轮询用：全量 events / inventory，无 project_id。
_PROJECT_LIFECYCLE_FEED_ROUTE: tuple[str, str] = ("POST", "/projects/actions/lifecycle")

# team.list 目录态（TeamPanel）：params 无业务 session_id。会话选择器仍走
# /sessions/{session_id}/teams（见 _ROUTE_ROWS / _lookup_route）。
_TEAM_LIST_CATALOG_ROUTE: tuple[str, str] = ("GET", "/teams")
_TEAM_LIST_SESSION_ROUTE: tuple[str, str] = ("GET", "/sessions/{session_id}/teams")


def declared_http_routes() -> tuple[tuple[str, str, str], ...]:
    """返回实际要注册的 ``(方法名, 动词, 路径)``。没有处理函数的不出现。"""
    chosen: dict[tuple[str, str], str] = {}
    # 固定 /projects/actions/... 必须先于 /projects/{project_id}/... 注册，
    # 否则 Starlette 会把 ``actions`` 当成 project_id。
    if method_has_http_handler("project.lifecycle"):
        chosen[_PROJECT_LIFECYCLE_FEED_ROUTE] = "project.lifecycle"
    # 目录态与会话态两条 URL 都要挂上；表里的 team.list 只保留会话路径。
    if method_has_http_handler("team.list"):
        chosen[_TEAM_LIST_CATALOG_ROUTE] = "team.list"
    for method, (verb, path) in REST_ROUTES.items():
        if not method_has_http_handler(method):
            continue
        key = (verb, path)
        if key not in chosen:
            chosen[key] = method
    return tuple((method, verb, path) for (verb, path), method in chosen.items())


def _lookup_route(
    method: str,
    *,
    is_stream: bool,
    params: Mapping[str, Any] | None = None,
) -> tuple[str, str]:
    if method in {"chat.send", "chat.resume"}:
        path = "/chat/completions" if method == "chat.send" else "/chat/resume"
        return "POST", path
    if method == "history.get" and is_stream and method_has_http_handler(method):
        return "GET", "/sessions/{session_id}/history/stream"
    if method == "project.lifecycle" and method_has_http_handler(method):
        feed = params or {}
        if feed.get("events") or feed.get("inventory"):
            return _PROJECT_LIFECYCLE_FEED_ROUTE
    # 业务 params 有 session_id → 会话选择器；否则目录态（勿用信封亲和号分路）。
    if method == "team.list" and method_has_http_handler(method):
        sid = str((params or {}).get("session_id") or "").strip()
        return _TEAM_LIST_SESSION_ROUTE if sid else _TEAM_LIST_CATALOG_ROUTE
    found = REST_ROUTES.get(method)
    if found is not None and method_has_http_handler(method):
        return found[0], found[1]
    extra = _enterprise_pod_route(method)
    if extra is not None:
        return extra
    raise HttpMethodNotHandled(f"这个方法还没有 HTTP 处理: {method}")


def _enterprise_pod_route(method: str) -> tuple[str, str] | None:
    """企业版从 Gateway 企业平面取专家包专用网址。个人版不加载该模块。"""
    from agent_gateway.enterprise.edition import is_enterprise

    if not is_enterprise():
        return None
    from agent_gateway.enterprise.capabilities.experts.http_routes import pod_http_routes

    return pod_http_routes().get(method)


_PATH_SEGMENT_NON_SCALAR = (list, tuple, dict, set)


def _normalize_path_segment(key: str, value: Any) -> str:
    """路径占位符只接受标量；拒绝 list/dict 等，避免 ``[]`` 被编成 ``%5B%5D``（#169）。"""
    if isinstance(value, _PATH_SEGMENT_NON_SCALAR) or isinstance(value, bool):
        raise RestAssemblyError(
            f"REST 路径占位符 '{key}' 类型非法: {type(value).__name__}"
        )
    raw = value if isinstance(value, str) else str(value)
    if raw in (".", "..") or "/" in raw or "\\" in raw:
        # 与 AgentServer ``_safe_path_name`` 对齐；含分隔符会破坏单段路径。
        raise RestAssemblyError(f"REST 路径占位符 '{key}' 含非法路径片段: {raw!r}")
    return raw


def _fill_path(template: str, values: Mapping[str, Any]) -> tuple[str, set[str]]:
    used: set[str] = set()
    missing: list[str] = []

    def _replace(match: re.Match[str]) -> str:
        key = match.group(1)
        if key not in values or values[key] is None or values[key] == "":
            missing.append(key)
            return match.group(0)
        raw = _normalize_path_segment(key, values[key])
        used.add(key)
        return quote(raw, safe="")

    filled = _PATH_PLACEHOLDER.sub(_replace, template)
    if missing:
        raise RestAssemblyError(f"REST 路径缺占位符 {missing}: {template}")
    return filled, used


def _remaining_params(params: Mapping[str, Any], used: set[str]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in params.items():
        if key in used or value is None:
            continue
        out[key] = value
    return out


def _query_values(remaining: Mapping[str, Any]) -> dict[str, str]:
    query: dict[str, str] = {}
    for key, value in remaining.items():
        if isinstance(value, (dict, list)):
            query[key] = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
        else:
            query[key] = str(value)
    return query


def assemble_rest_request(envelope: E2AEnvelope, *, base_url: str) -> AssembledRestRequest:
    """信封 → REST/SSE；body 保持纯 params，上下文通过内部 header 映射。"""
    method = str(envelope.method or "").strip()
    if not method:
        raise RestAssemblyError("envelope.method 为空，无法组装 REST")

    values: dict[str, Any] = dict(envelope.params or {})
    verb, template = _lookup_route(
        method,
        is_stream=bool(envelope.is_stream),
        params=values,
    )
    if method in _METHODS_WITHOUT_PARAM_SESSION_ID:
        # 勿 setdefault 信封 session_id；并剥掉 params 里误带的客户端临时 id。
        values.pop("session_id", None)
    elif (
        envelope.session_id
        and not values.get("session_id")
        and "{session_id}" in template
    ):
        # 仅当路径需要占位时才用信封回填。目录态 team.list（/teams）不得把
        # shared_user_* / webhttp_* 亲和号写进 query，否则会误进会话分支。
        values["session_id"] = envelope.session_id

    filled, used = _fill_path(template, values)
    remaining = _remaining_params(values, used)
    api_root = normalize_agent_http_base(base_url)
    url = urljoin(api_root + "/", filled.lstrip("/"))

    accept = "text/event-stream" if envelope.is_stream else "application/json"
    headers = identity_headers(envelope, accept=accept)
    json_body: dict[str, Any] | None = None
    query: dict[str, str] | None = None
    if verb == "GET" or template.endswith("/history/stream"):
        query = _query_values(remaining) or None
    else:
        headers["Content-Type"] = "application/json"
        json_body = remaining
    return AssembledRestRequest(
        verb=verb,
        url=url,
        headers=headers,
        json_body=json_body,
        query=query,
        used_rpc_fallback=False,
    )
