/**
 * 北向 A2 HTTP/SSE 客户端（``getWebTransport()==='http'``：显式 transport 或企业默认）。
 * 对外口与 WebClient 相同：connect / request / on。映射与泵流只发生在这里。
 */
import {
  WebConnectOptions,
  WebConnectionState,
  WebError,
  WebRequestOptions,
  WsEvent,
} from '../types';
import { permissionQuestionKind } from '../stores/pendingQuestionQueue';
import { getGatewayHttpBase } from '../utils/env';
import { getDefaultRequestTimeoutMs } from '../utils/requestTimeout';
import { isEnterprise } from '../edition';
import i18n from '../i18n';
import { buildRuntimeIdentityHeaders } from './runtimeScope';
import { createSessionEventGate } from './sessionEventGate';
import { createRequestIdGenerator } from './requestId';
import { PauseBufferHook, PAUSABLE_STREAM_EVENTS } from './webClient';
import { withExpertUiLanguage } from './expertUiLanguage';
import { withSwarmChatSurface } from './swarmChatSurface';
import { clearRequestParams, requestParamBinder } from '../features/webui/client/requestParams';
import {
  isChatSseTerminal,
  isSseOutboundOverflow,
  isSteerReceiptSseTerminal,
  isSteerSessionInputParams,
  selectReplyStreamsToYield,
} from './webHttpSseLifecycle';

export {
  isChatSseTerminal,
  isSseOutboundOverflow,
  isSteerReceiptSseTerminal,
  isSteerSessionInputParams,
} from './webHttpSseLifecycle';


import { hasManagerSessionCredentials, getManagerAccessToken, managerAuthenticatedFetch } from '../auth/manager/authSession';
import { isLoginAuthSimulateEnabled } from '../auth/config';
import { classifyCronLiveEvent, waitForCronHistory } from '../features/cron/cronLiveEvent';
import { isTeamAgentMode } from '../features/planMode/wireMode';
import { setTeamSessionLive } from './sessionLive';
import { useChatStore } from '../stores/chatStore';
import { useSessionStore } from '../stores/sessionStore';
import { useWorkspaceStore } from '../stores/workspaceStore';

type EventHandler = (event: WsEvent) => void;
type TypedEventHandler<TPayload> = (event: WsEvent & { payload: TPayload }) => void;
type StateHandler = (state: WebConnectionState) => void;

/** Mirrors WebClient pending.awaitRuntimeAccepted for HTTP SSE admission. */
interface RuntimeAckPending {
  resolve: (value: unknown) => void;
  reject: (reason?: unknown) => void;
}

function turnOffLiveLamp(sessionId: string): void {
  const runtime = useChatStore.getState().getRuntime(sessionId);
  if (!runtime?.isProcessing) return;
  useChatStore.getState().setProcessing(sessionId, false);
  useChatStore.getState().setThinking(sessionId, false);
  const sessionPatch = {
    is_processing: false,
    updated_at: new Date().toISOString(),
  };
  useSessionStore.getState().updateSession(sessionId, sessionPatch);
  useWorkspaceStore.getState().patchSession(sessionId, sessionPatch);
}

const MAX_RECONNECT_ATTEMPTS = 5;
/**
 * 后台会话可同时持有的回复连接数。HTTP/1.1 对同一域名只给 6 条连接：后台最多 2 条，
 * 前台会话的回复连接和 /live 各 1 条，剩下至少 2 条留给普通请求或别的标签页。
 */
const MAX_BACKGROUND_REPLY_STREAMS = 2;

/** 企业版刷新/关页会 abort 进行中的 SSE；此时勿发 interrupt，让 Agent 后台继续。 */
let pageUnloading = false;
if (typeof window !== 'undefined') {
  const markPageUnloading = (event: Event) => {
    // bfcache（pagehide persisted=true）页面会回来，不算卸载（同 authStore 语义）。
    if (event.type === 'pagehide' && (event as PageTransitionEvent).persisted) {
      return;
    }
    pageUnloading = true;
  };
  const clearPageUnloading = () => {
    pageUnloading = false;
  };
  // capture：尽量早于 SSE finally / fetch abort 回调，减少竞态漏发 cancel。
  window.addEventListener('pagehide', markPageUnloading, true);
  window.addEventListener('beforeunload', markPageUnloading, true);
  window.addEventListener('pageshow', clearPageUnloading, true);
}

/** 企业版自动 cancel 是否应跳过（仅刷新/关页卸载，不含普通后台标签）。 */
function shouldSkipEnterpriseAutoInterrupt(): boolean {
  return isEnterprise() && pageUnloading;
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return Boolean(value) && typeof value === 'object' && !Array.isArray(value);
}

function pickHeaderString(value: unknown): string | undefined {
  if (typeof value !== 'string') {
    return undefined;
  }
  const normalized = value.trim();
  return normalized || undefined;
}

type HttpVerb = 'GET' | 'POST' | 'PUT' | 'PATCH' | 'DELETE';
type RestKind = 'unary' | 'sse' | 'history-stream';

export class RestAssemblyError extends Error {
  readonly missing: string[];

  constructor(message: string, missing: string[] = []) {
    super(message);
    this.name = 'RestAssemblyError';
    this.missing = missing;
  }
}

interface AssembledWebRest {
  method: string;
  verb: HttpVerb;
  url: string;
  query: Record<string, string> | null;
  jsonBody: Record<string, unknown> | null;
  kind: RestKind;
}

interface RouteRow {
  verb: HttpVerb;
  path: string;
  kind: RestKind;
}

const ROUTES: Record<string, RouteRow> = {
  'marketplace.auth_mode': { verb: 'GET', path: '/marketplace/auth-mode', kind: 'unary' },
  'assets.publish.describe': { verb: 'POST', path: '/marketplace/asset-publish/describe', kind: 'unary' },
  'app_market.set_access': { verb: 'POST', path: '/app-market/set-access', kind: 'unary' },
  'app_market.mcp_tools': { verb: 'POST', path: '/app-market/mcp-tools', kind: 'unary' },
  'app_market.mcp_call': { verb: 'POST', path: '/app-market/mcp-call', kind: 'unary' },
  'app_market.discover': { verb: 'POST', path: '/app-market/discover', kind: 'unary' },
  'app_market.list': { verb: 'POST', path: '/app-market/list', kind: 'unary' },
  'app_market.instances': { verb: 'POST', path: '/app-market/instances', kind: 'unary' },
  'app_market.market_list': { verb: 'POST', path: '/app-market/market-list', kind: 'unary' },
  'app_market.market_detail': { verb: 'POST', path: '/app-market/market-detail', kind: 'unary' },
  'app_market.install_dir_default': { verb: 'POST', path: '/app-market/install-dir-default', kind: 'unary' },
  'app_market.pack': { verb: 'POST', path: '/app-market/pack', kind: 'unary' },
  'app_market.install': { verb: 'POST', path: '/app-market/install', kind: 'unary' },
  'app_market.install_status': { verb: 'POST', path: '/app-market/install-status', kind: 'unary' },
  'app_market.check_env': { verb: 'POST', path: '/app-market/check-env', kind: 'unary' },
  'app_market.install_cancel': { verb: 'POST', path: '/app-market/install-cancel', kind: 'unary' },
  'assets.publish.prepare': { verb: 'POST', path: '/marketplace/asset-publish/prepare', kind: 'unary' },
  'assets.publish.commit': { verb: 'POST', path: '/marketplace/asset-publish/commit', kind: 'unary' },
  'assets.publish.status': { verb: 'POST', path: '/marketplace/asset-publish/status', kind: 'unary' },
  'assets.publish.records': { verb: 'POST', path: '/marketplace/asset-publish/records', kind: 'unary' },
  'assets.publish.local_status': { verb: 'POST', path: '/marketplace/asset-publish/local-status', kind: 'unary' },
  'media.persist': { verb: 'POST', path: '/sessions/{session_id}/media', kind: 'unary' },
  'media.discard': { verb: 'DELETE', path: '/sessions/{session_id}/media', kind: 'unary' },
  // session.assets.remove 暂不提供 HTTP。 gateway中 DELETE 一条因协议枚举缺失不可达
  'session.assets.list': { verb: 'GET', path: '/sessions/{session_id}/assets', kind: 'unary' },
  'session.assets.register': { verb: 'POST', path: '/sessions/{session_id}/assets', kind: 'unary' },
  'session.assets.rename': {
    verb: 'PATCH',
    path: '/sessions/{session_id}/assets/{asset_id}',
    kind: 'unary',
  },
  'document.persist': { verb: 'POST', path: '/sessions/{session_id}/documents', kind: 'unary' },
  'document.formats': { verb: 'GET', path: '/documents/formats', kind: 'unary' },
  'file.import_url': { verb: 'POST', path: '/sessions/{session_id}/files/import', kind: 'unary' },
  'connection.status': { verb: 'GET', path: '/connection/status', kind: 'unary' },
  'session.list': { verb: 'GET', path: '/sessions', kind: 'unary' },
  'session.create': { verb: 'POST', path: '/sessions', kind: 'unary' },
  'session.get_metadata': { verb: 'GET', path: '/sessions/{session_id}', kind: 'unary' },
  'session.rename': { verb: 'PATCH', path: '/sessions/{session_id}', kind: 'unary' },
  'session.pin': { verb: 'PATCH', path: '/sessions/{session_id}', kind: 'unary' },
  'session.delete': { verb: 'DELETE', path: '/sessions/{session_id}', kind: 'unary' },
  'session.archive': { verb: 'POST', path: '/sessions/actions/archive', kind: 'unary' },
  'session.unarchive': { verb: 'POST', path: '/sessions/actions/unarchive', kind: 'unary' },
  'session.archived.list': { verb: 'GET', path: '/archived-sessions', kind: 'unary' },
  'project.sessions.archive': {
    verb: 'POST',
    path: '/projects/{project_id}/sessions/actions/archive',
    kind: 'unary',
  },
  'project.sessions.delete_archived': {
    verb: 'POST',
    path: '/projects/{project_id}/sessions/actions/delete-archived',
    kind: 'unary',
  },
  'session.switch': { verb: 'POST', path: '/sessions/{session_id}/actions/switch', kind: 'unary' },
  // 企业 HTTP 传输：缺此行会在客户端直接 METHOD_NOT_FOUND（兜底「请求失败」），
  // 请求到不了网关；模型下拉可乐观切换，但持久化失败红字一直挂着。
  'session.selection.set': {
    verb: 'POST',
    path: '/sessions/{session_id}/actions/selection',
    kind: 'unary',
  },
  // 企业 HTTP：缺此行会在客户端直接 METHOD_NOT_FOUND，切回会话时读不到推荐词。
  'prompt_suggestion.get': {
    verb: 'GET',
    path: '/sessions/{session_id}/prompt-suggestions',
    kind: 'unary',
  },
  'prompt_suggestion.event': {
    verb: 'POST',
    path: '/sessions/{session_id}/prompt-suggestions/events',
    kind: 'unary',
  },
  // 企业 HTTP：缺这些行时欢迎页话题卡片 / 设置页模型配置会在发请求前 METHOD_NOT_FOUND。
  'topic_starters.get': {
    verb: 'GET',
    path: '/sessions/{session_id}/topic-starters',
    kind: 'unary',
  },
  'topic_starters.event': {
    verb: 'POST',
    path: '/sessions/{session_id}/topic-starters/events',
    kind: 'unary',
  },
  // status / select_model 不走企业 HTTP：个人版设置页走 WebSocket；企业模型用模板 id。
  'history.get': { verb: 'GET', path: '/sessions/{session_id}/history', kind: 'history-stream' },
  'chat.send': { verb: 'POST', path: '/chat/completions', kind: 'sse' },
  'chat.interrupt': { verb: 'POST', path: '/chat/{session_id}/actions/interrupt', kind: 'unary' },
  'chat.user_answer': { verb: 'POST', path: '/chat/{session_id}/actions/answer', kind: 'unary' },
  // SwarmFlow 人工轮回复：企业 HTTP 传输层的北向路由，缺行会在客户端直接抛
  // METHOD_NOT_FOUND（兜底文案"请求失败"），请求根本到不了网关。
  'chat.swarmflow_reply': { verb: 'POST', path: '/chat/{session_id}/actions/swarmflow-reply', kind: 'unary' },
  // SwarmFlow 运行控制（详情面板任务进度的暂停/恢复/停止）：同上，缺行在客户端
  // 直接 METHOD_NOT_FOUND，请求到不了网关；网关侧 rest_map 已有对应三条路由。
  // 企业 HTTP：命令目录、/compact 提交＋状态轮询与 /mcp 查询。缺行会在客户端
  // 直接 METHOD_NOT_FOUND，请求到不了网关。
  'commands.list': { verb: 'GET', path: '/commands', kind: 'unary' },
  'command.compact': { verb: 'POST', path: '/sessions/{session_id}/commands/compact', kind: 'unary' },
  'command.compact.status': {
    verb: 'GET',
    path: '/sessions/{session_id}/commands/compact/{operation_id}',
    kind: 'unary',
  },
  'command.mcp': { verb: 'POST', path: '/sessions/{session_id}/commands/mcp', kind: 'unary' },
  'swarmflow.pause': { verb: 'POST', path: '/sessions/{session_id}/swarmflow/actions/pause', kind: 'unary' },
  'swarmflow.resume': { verb: 'POST', path: '/sessions/{session_id}/swarmflow/actions/resume', kind: 'unary' },
  'swarmflow.stop': { verb: 'POST', path: '/sessions/{session_id}/swarmflow/actions/stop', kind: 'unary' },
  'config.get': { verb: 'GET', path: '/config', kind: 'unary' },
  'models.list': { verb: 'GET', path: '/models', kind: 'unary' },
  'a2a.outbound.list': { verb: 'GET', path: '/a2a/outbound/agents', kind: 'unary' },
  'a2a.outbound.enabled.update': { verb: 'PATCH', path: '/a2a/outbound/agents/{agent_id}/enabled', kind: 'unary' },
  'a2a.outbound.dispatch.list': { verb: 'GET', path: '/a2a/outbound/dispatches', kind: 'unary' },
  'locale.get_conf': { verb: 'GET', path: '/locale', kind: 'unary' },
  'locale.set_conf': { verb: 'PUT', path: '/locale', kind: 'unary' },
  'permissions.session.authorization_mode.get': { verb: 'GET', path: '/permissions/session-authorization-mode', kind: 'unary' },
  'permissions.session.authorization_mode.set': { verb: 'POST', path: '/permissions/session-authorization-mode', kind: 'unary' },
  'cron.job.list': { verb: 'GET', path: '/cron/jobs', kind: 'unary' },
  'cron.job.create': { verb: 'POST', path: '/cron/jobs', kind: 'unary' },
  'cron.job.meta': { verb: 'GET', path: '/cron/jobs/meta', kind: 'unary' },
  'cron.job.get': { verb: 'GET', path: '/cron/jobs/{id}', kind: 'unary' },
  'cron.job.update': { verb: 'PATCH', path: '/cron/jobs/{id}', kind: 'unary' },
  'cron.job.delete': { verb: 'DELETE', path: '/cron/jobs/{id}', kind: 'unary' },
  'cron.job.toggle': { verb: 'POST', path: '/cron/jobs/{id}/actions/toggle', kind: 'unary' },
  'cron.job.preview': { verb: 'POST', path: '/cron/jobs/{id}/actions/preview', kind: 'unary' },
  'cron.job.run_now': { verb: 'POST', path: '/cron/jobs/{id}/actions/run-now', kind: 'unary' },
  'skills.list': { verb: 'GET', path: '/skills', kind: 'unary' },
  'skills.list_page': { verb: 'GET', path: '/skills/query', kind: 'unary' },
  'agent_templates.list': { verb: 'GET', path: '/agent-templates', kind: 'unary' },
  'agent_templates.show': { verb: 'GET', path: '/agent-templates/{id}', kind: 'unary' },
  'agent_templates.file.list': { verb: 'GET', path: '/agent-templates/{id}/files', kind: 'unary' },
  'agent_templates.file.read': { verb: 'GET', path: '/agent-templates/{id}/files/content', kind: 'unary' },
  'agent_templates.create': { verb: 'POST', path: '/agent-templates/actions/create', kind: 'unary' },
  'agent_templates.update': { verb: 'PUT', path: '/agent-templates/{id}', kind: 'unary' },
  'agent_templates.delete': { verb: 'POST', path: '/agent-templates/{id}/actions/delete', kind: 'unary' },
  'agent_templates.install': { verb: 'POST', path: '/agent-templates/{id}/actions/install', kind: 'unary' },
  'agent_templates.uninstall': { verb: 'POST', path: '/agent-templates/{id}/actions/uninstall', kind: 'unary' },
  'agent_groups.list': { verb: 'GET', path: '/agent-groups', kind: 'unary' },
  'agent_groups.show': { verb: 'GET', path: '/agent-groups/{id}', kind: 'unary' },
  'agent_groups.file.list': { verb: 'GET', path: '/agent-groups/{id}/files', kind: 'unary' },
  'agent_groups.file.read': { verb: 'GET', path: '/agent-groups/{id}/files/content', kind: 'unary' },
  'agent_groups.create': { verb: 'POST', path: '/agent-groups', kind: 'unary' },
  'agent_groups.update': { verb: 'PATCH', path: '/agent-groups/{id}', kind: 'unary' },
  'agent_groups.install': { verb: 'POST', path: '/agent-groups/{id}/actions/install', kind: 'unary' },
  'agent_groups.uninstall': { verb: 'POST', path: '/agent-groups/{id}/actions/uninstall', kind: 'unary' },
  'skills.installed': { verb: 'GET', path: '/skills/installed', kind: 'unary' },
  'skills.files.list': { verb: 'GET', path: '/skills/{name}/files', kind: 'unary' },
  'skills.files.get': { verb: 'GET', path: '/skills/{name}/files/content', kind: 'unary' },
  'skills.versions.list': { verb: 'GET', path: '/skills/{name}/versions', kind: 'unary' },
  'skills.get': { verb: 'GET', path: '/skills/{name}', kind: 'unary' },
  'skills.install': { verb: 'POST', path: '/skills/actions/install', kind: 'unary' },
  'skills.uninstall': { verb: 'POST', path: '/skills/actions/uninstall', kind: 'unary' },
  'skills.uninstall_batch': { verb: 'POST', path: '/skills/actions/uninstall-batch', kind: 'unary' },
  'skills.toggle': { verb: 'POST', path: '/skills/actions/toggle', kind: 'unary' },
  'skills.import_local': { verb: 'POST', path: '/skills/actions/import-local', kind: 'unary' },
  'skills.import_upload': { verb: 'POST', path: '/skills/actions/import-upload', kind: 'unary' },
  'skills.source.providers': { verb: 'GET', path: '/skills/sources', kind: 'unary' },
  'skills.source.search': { verb: 'GET', path: '/skills/sources/search', kind: 'unary' },
  'skills.source.install': { verb: 'POST', path: '/skills/sources/actions/install', kind: 'unary' },
  'skills.updates.check': { verb: 'GET', path: '/skills/updates', kind: 'unary' },
  'skills.update': { verb: 'POST', path: '/skills/actions/update', kind: 'unary' },
  'skills.teamskillshub.info': { verb: 'GET', path: '/skills/teamskillshub', kind: 'unary' },
  'skills.retrieval.status': { verb: 'GET', path: '/skills/retrieval/status', kind: 'unary' },
  'skills.retrieval.tree': { verb: 'GET', path: '/skills/retrieval/tree', kind: 'unary' },
  'skills.retrieval.index_build': { verb: 'POST', path: '/skills/retrieval/actions/index-build', kind: 'unary' },
  'skills.retrieval.index_cancel': { verb: 'POST', path: '/skills/retrieval/actions/index-cancel', kind: 'unary' },
  // Connector marketplace (enterprise HTTP; paths align with gateway mapped + pod_rest_map).
  'mcp.list': { verb: 'POST', path: '/mcp/actions/list', kind: 'unary' },
  'mcp.sources.providers': { verb: 'POST', path: '/mcp/actions/sources-providers', kind: 'unary' },
  'mcp.show': { verb: 'POST', path: '/mcp/actions/show', kind: 'unary' },
  'mcp.install': { verb: 'POST', path: '/mcp/actions/install', kind: 'unary' },
  'mcp.uninstall': { verb: 'POST', path: '/mcp/actions/uninstall', kind: 'unary' },
  'mcp.connect': { verb: 'POST', path: '/mcp/actions/connect', kind: 'unary' },
  'mcp.wait_auth': { verb: 'POST', path: '/mcp/actions/wait-auth', kind: 'unary' },
  'mcp.cancel_connect': { verb: 'POST', path: '/mcp/actions/cancel-connect', kind: 'unary' },
  'mcp.disconnect': { verb: 'POST', path: '/mcp/actions/disconnect', kind: 'unary' },
  'mcp.register_custom': { verb: 'POST', path: '/mcp/actions/register-custom', kind: 'unary' },
  'mcp.delete_custom': { verb: 'POST', path: '/mcp/actions/delete-custom', kind: 'unary' },
  'mcp.import_local': { verb: 'POST', path: '/mcp/actions/import-local', kind: 'unary' },
  'mcp.save_credentials': { verb: 'POST', path: '/mcp/actions/save-credentials', kind: 'unary' },
  'skills.marketplace.list': { verb: 'GET', path: '/skills/marketplace', kind: 'unary' },
  'skills.marketplace.add': { verb: 'POST', path: '/skills/marketplace', kind: 'unary' },
  'skills.marketplace.remove': { verb: 'POST', path: '/skills/marketplace/actions/remove', kind: 'unary' },
  'skills.marketplace.toggle': { verb: 'POST', path: '/skills/marketplace/actions/toggle', kind: 'unary' },
  'skills.clawhub.get_token': { verb: 'GET', path: '/skills/clawhub/token', kind: 'unary' },
  'skills.clawhub.set_token': { verb: 'PUT', path: '/skills/clawhub/token', kind: 'unary' },
  'skills.clawhub.search': { verb: 'GET', path: '/skills/clawhub/search', kind: 'unary' },
  'skills.clawhub.download': { verb: 'POST', path: '/skills/clawhub/actions/download', kind: 'unary' },
  'skills.skillnet.search': { verb: 'POST', path: '/skills/skillnet/actions/search', kind: 'unary' },
  'skills.skillnet.install': { verb: 'POST', path: '/skills/skillnet/actions/install', kind: 'unary' },
  'skills.skillnet.install_status': { verb: 'GET', path: '/skills/skillnet/install-status', kind: 'unary' },
  'skills.skillnet.evaluate': { verb: 'POST', path: '/skills/skillnet/actions/evaluate', kind: 'unary' },
  'skills.evolution.get': { verb: 'GET', path: '/skills/evolution', kind: 'unary' },
  'skills.evolution.save': { verb: 'PUT', path: '/skills/evolution', kind: 'unary' },
  'project.list': { verb: 'GET', path: '/projects', kind: 'unary' },
  'project.info': { verb: 'GET', path: '/projects/{project_id}', kind: 'unary' },
  'project.get_sessions': { verb: 'GET', path: '/projects/{project_id}/sessions', kind: 'unary' },
  'project.get_cron_sessions': { verb: 'GET', path: '/projects/{project_id}/cron-sessions', kind: 'unary' },
  'project.create': { verb: 'POST', path: '/projects', kind: 'unary' },
  'project.rename': { verb: 'PATCH', path: '/projects/{project_id}', kind: 'unary' },
  'project.pin': { verb: 'POST', path: '/projects/{project_id}/actions/pin', kind: 'unary' },
  'project.remove': { verb: 'DELETE', path: '/projects/{project_id}', kind: 'unary' },
  'project.restore': { verb: 'POST', path: '/projects/actions/restore', kind: 'unary' },
  'project.pinned_sessions': { verb: 'GET', path: '/projects/pinned-sessions', kind: 'unary' },
  'workspace.tree': { verb: 'GET', path: '/workspace/tree', kind: 'unary' },
  'workspace.usage': { verb: 'GET', path: '/workspace/usage', kind: 'unary' },
  'workspace.entries.delete': { verb: 'DELETE', path: '/workspace/entries', kind: 'unary' },
  'workspace.preview': { verb: 'GET', path: '/workspace/preview', kind: 'unary' },
  'im.hosting.status': { verb: 'GET', path: '/im/hosting/status', kind: 'unary' },
  'im.hosting.discover': { verb: 'GET', path: '/im/hosting/discover', kind: 'unary' },
  'im.hosting.targets.list': { verb: 'GET', path: '/im/hosting/targets', kind: 'unary' },
  'im.hosting.targets.add': { verb: 'POST', path: '/im/hosting/targets', kind: 'unary' },
  'im.hosting.targets.patch': { verb: 'PATCH', path: '/im/hosting/targets/{id}', kind: 'unary' },
  'im.hosting.targets.delete': { verb: 'DELETE', path: '/im/hosting/targets/{id}', kind: 'unary' },
  'im.hosting.policy.get': { verb: 'GET', path: '/im/hosting/policy', kind: 'unary' },
  'im.hosting.policy.patch': { verb: 'PATCH', path: '/im/hosting/policy', kind: 'unary' },
  'im.hosting.poll_now': { verb: 'POST', path: '/im/hosting/actions/poll-now', kind: 'unary' },
  'im.hosting.history': { verb: 'GET', path: '/im/hosting/targets/{id}/history', kind: 'unary' },
  'im.hosting.login.start': { verb: 'POST', path: '/im/hosting/login/start', kind: 'unary' },
  'im.hosting.login.status': { verb: 'GET', path: '/im/hosting/login/status', kind: 'unary' },
  'a4p.config.get': { verb: 'GET', path: '/a4p/config', kind: 'unary' },
  'a4p.config.update': { verb: 'PUT', path: '/a4p/config', kind: 'unary' },
  'a4p.authorization.pending': { verb: 'GET', path: '/a4p/authorization/pending', kind: 'unary' },
  'a4p.authorization.complete': {
    verb: 'POST',
    path: '/a4p/authorization/actions/complete',
    kind: 'unary',
  },
  'a4p.authorization.reject': {
    verb: 'POST',
    path: '/a4p/authorization/actions/reject',
    kind: 'unary',
  },
  'a4p.authorization.reprepare': {
    verb: 'POST',
    path: '/a4p/authorization/actions/reprepare',
    kind: 'unary',
  },
  'team.list': { verb: 'GET', path: '/teams', kind: 'unary' },
  'team.history.get': { verb: 'GET', path: '/sessions/{session_id}/team/history', kind: 'unary' },
  'team.snapshot': { verb: 'GET', path: '/sessions/{session_id}/team/snapshot', kind: 'unary' },
  'team.stop': { verb: 'POST', path: '/teams/actions/stop', kind: 'unary' },
  'team.delete': { verb: 'DELETE', path: '/teams/{team_name}', kind: 'unary' },
  'team.quota.get': { verb: 'GET', path: '/teams/quota', kind: 'unary' },
  // 统一资产导入导出：包体经 /file-api/assets/upload-temp 上传、
  // /file-api/download 短效链接下载，此处只登记控制面 RPC，
  // 路径与服务端 pod_rest_map 的声明一致。
  // assets.stage_local 有意不登记，依据链：唯一调用方是上传对话框的桌面
  // 通道，其前置 desktopReady 要求桌面壳 pywebview 桥（hooks/
  // useDesktopLocalFilePickerReady → localFilePicker.isDesktopShell），
  // 纯浏览器部署（含企业版默认 HTTP 传输）不存在该桥，触达不到此 RPC；
  // 桌面壳页面的传输方式由 app_web._runtime_web_transport 注入，个人版
  // 默认 websocket。该前提不止是注释断言：features/assetTransfer 的
  // stageLocalAssetPackage 在发请求前做运行时校验，http 传输直接抛
  // ASSET_UPLOAD_FAILED 契约码，不会落到路由装配层的晦涩失败。若未来
  // 出现 WEB_TRANSPORT=http 显式覆盖的桌面形态，须先在服务端
  // pod_rest_map 声明 REST 路由并过安全评审（HTTP 北向不得获得「按服务端
  // 任意路径复制 .zip」能力），再移除该校验，只补本映射会 404。
  'assets.export': { verb: 'POST', path: '/assets/export', kind: 'unary' },
  'assets.import': { verb: 'POST', path: '/assets/import', kind: 'unary' },
  'assets.stage_url': { verb: 'POST', path: '/assets/actions/stage-url', kind: 'unary' },
  // v0.2.11 发布说明公示的专家/专家团导出别名，服务端与 assets.export 共用编排层；
  // 这里按方法名单独登记，路由保留别名而不是折回 assets.export。
  'agent_templates.export_local': {
    verb: 'POST',
    path: '/agent-templates/export-local',
    kind: 'unary',
  },
  'agent_groups.export_local': {
    verb: 'POST',
    path: '/agent-groups/export-local',
    kind: 'unary',
  },
};

const PATH_PLACEHOLDER = /\{([A-Za-z_][A-Za-z0-9_]*)\}/g;

export function lookupWebRestRoute(method: string): RouteRow | null {
  return ROUTES[method] ?? null;
}

function joinGatewayUrl(baseUrl: string, path: string): string {
  const base = baseUrl.replace(/\/+$/, '');
  const rel = path.startsWith('/') ? path : `/${path}`;
  return `${base}${rel}`;
}

function fillPath(
  template: string,
  params: Record<string, unknown>
): { path: string; used: Set<string> } {
  const used = new Set<string>();
  const missing: string[] = [];
  const path = template.replace(PATH_PLACEHOLDER, (_all, key: string) => {
    const value = params[key];
    if (value === undefined || value === null || String(value) === '') {
      missing.push(key);
      return _all;
    }
    used.add(key);
    return encodeURIComponent(String(value));
  });
  if (missing.length > 0) {
    throw new RestAssemblyError(`REST 路径缺占位符 ${missing.join(',')}: ${template}`, missing);
  }
  return { path, used };
}

function remainingParams(
  params: Record<string, unknown>,
  used: Set<string>
): Record<string, unknown> {
  const out: Record<string, unknown> = {};
  for (const [key, value] of Object.entries(params)) {
    if (used.has(key) || value === undefined) {
      continue;
    }
    out[key] = value;
  }
  return out;
}

function queryValues(remaining: Record<string, unknown>): Record<string, string> | null {
  const query: Record<string, string> = {};
  for (const [key, value] of Object.entries(remaining)) {
    if (value === null) {
      continue;
    }
    if (typeof value === 'object') {
      query[key] = JSON.stringify(value);
    } else {
      query[key] = String(value);
    }
  }
  return Object.keys(query).length > 0 ? query : null;
}

function applyMethodBody(
  method: string,
  remaining: Record<string, unknown>
): Record<string, unknown> {
  if (method === 'chat.send') {
    const body: Record<string, unknown> = { ...remaining, enable_streaming: true };
    if (body.query == null && body.content != null) {
      body.query = body.content;
    } else if (body.content == null && body.query != null) {
      body.content = body.query;
    }
    return body;
  }
  return remaining;
}

export function assembleWebRest(
  method: string,
  params: Record<string, unknown> | undefined,
  baseUrl: string
): AssembledWebRest | null {
  const name = method.trim();
  if (!name) {
    throw new RestAssemblyError('method 为空，无法组装 REST');
  }
  const row = lookupWebRestRoute(name);
  if (!row) {
    return null;
  }
  const values = { ...(params ?? {}) };
  const { path, used } = fillPath(row.path, values);
  const remaining = applyMethodBody(name, remainingParams(values, used));
  const useQuery = row.verb === 'GET' || row.kind === 'history-stream';
  return {
    method: name,
    verb: row.verb,
    url: joinGatewayUrl(baseUrl, path),
    query: useQuery ? queryValues(remaining) : null,
    jsonBody: useQuery ? null : remaining,
    kind: row.kind,
  };
}

function appendQuery(url: string, query: Record<string, string> | null): string {
  if (!query) {
    return url;
  }
  const encoded = Object.entries(query)
    .map(([key, value]) => `${encodeURIComponent(key)}=${encodeURIComponent(value)}`)
    .join('&');
  return encoded ? `${url}?${encoded}` : url;
}

interface UnaryOk {
  ok: true;
  payload: unknown;
  requestId?: string;
}

interface UnaryFail {
  ok: false;
  message: string;
  code?: string;
  requestId?: string;
  details?: Record<string, unknown>;
}

type UnaryResult = UnaryOk | UnaryFail;

interface SseFrame {
  event?: string;
  data?: string;
  id?: string;
}

function errorFields(error: unknown): { message: string; code?: string; details?: Record<string, unknown> } {
  if (typeof error === 'string' && error.trim()) {
    return { message: error };
  }
  if (isRecord(error)) {
    const message =
      typeof error.message === 'string' && error.message.trim()
        ? error.message
        : typeof error.error === 'string'
          ? error.error
          : 'request failed';
    const code = typeof error.code === 'string' ? error.code : undefined;
    const details = isRecord(error.details) ? error.details : undefined;
    return { message, code, details };
  }
  return { message: 'request failed' };
}

export function unwrapHttpUnary(input: unknown, status?: number): UnaryResult {
  if (!isRecord(input)) {
    return { ok: false, message: 'empty http response', code: 'HTTP_ERROR' };
  }
  const requestId = typeof input.request_id === 'string' ? input.request_id : undefined;
  if (typeof input.ok === 'boolean') {
    if (input.ok) {
      const payload = input.data !== undefined ? input.data : input.payload;
      return { ok: true, payload: payload ?? {}, requestId };
    }
    const { message, code, details } = errorFields(input.error);
    return { ok: false, message, code, requestId, details };
  }
  if (input.agent_ready !== undefined) {
    return { ok: true, payload: input, requestId };
  }
  // 鉴权代理层（manager-web 同源反代等）返回 FastAPI/Starlette 的 {"detail": ...}
  // 错误形状——不是标准信封，但要给出真实原因而非笼统的 "invalid http envelope"。
  if (input.detail !== undefined) {
    const detail = input.detail;
    const message =
      typeof detail === 'string' && detail.trim()
        ? detail
        : 'request rejected';
    const code =
      status === 401 ? 'UNAUTHORIZED' : status === 403 ? 'FORBIDDEN' : 'HTTP_ERROR';
    return { ok: false, message, code, requestId };
  }
  return { ok: false, message: 'invalid http envelope', code: 'HTTP_ERROR', requestId };
}

function parseSseBlock(block: string): SseFrame | null {
  const trimmed = block.replace(/^\uFEFF/, '').trimEnd();
  if (!trimmed) {
    return null;
  }
  const frame: SseFrame = {};
  for (const rawLine of trimmed.split(/\r?\n/)) {
    if (!rawLine || rawLine.startsWith(':')) {
      continue;
    }
    const idx = rawLine.indexOf(':');
    const field = idx === -1 ? rawLine : rawLine.slice(0, idx);
    let value = idx === -1 ? '' : rawLine.slice(idx + 1);
    if (value.startsWith(' ')) {
      value = value.slice(1);
    }
    if (field === 'event') {
      frame.event = value;
    } else if (field === 'data') {
      frame.data = frame.data === undefined ? value : `${frame.data}\n${value}`;
    } else if (field === 'id') {
      frame.id = value;
    }
  }
  if (frame.event === undefined && frame.data === undefined && frame.id === undefined) {
    return null;
  }
  return frame;
}

export function consumeSseBuffer(buffer: string): { frames: SseFrame[]; rest: string } {
  const parts = buffer.split(/\r?\n\r?\n/);
  const rest = parts.pop() ?? '';
  const frames: SseFrame[] = [];
  for (const part of parts) {
    const frame = parseSseBlock(part);
    if (frame) {
      frames.push(frame);
    }
  }
  return { frames, rest };
}

function payloadFromData(
  data: string | undefined
): { payload: Record<string, unknown>; raw: Record<string, unknown> | null } {
  if (!data) {
    return { payload: {}, raw: null };
  }
  try {
    const parsed: unknown = JSON.parse(data);
    if (isRecord(parsed)) {
      if (isRecord(parsed.payload)) {
        return { payload: parsed.payload, raw: parsed };
      }
      return { payload: parsed, raw: parsed };
    }
    return { payload: { value: parsed }, raw: null };
  } catch {
    return { payload: { raw: data }, raw: null };
  }
}

function extractSseRequestId(
  raw: Record<string, unknown> | null,
  payload: Record<string, unknown>,
  frameId?: string
): string | undefined {
  if (raw) {
    const top = typeof raw.request_id === 'string' ? raw.request_id : undefined;
    if (top) return top;
  }
  const inner = typeof payload.request_id === 'string' ? payload.request_id : undefined;
  if (inner) return inner;
  const rid = typeof payload.rid === 'string' ? payload.rid : undefined;
  if (rid) return rid;
  const id = typeof frameId === 'string' ? frameId.trim() : '';
  return id || undefined;
}

export function sseFrameToWsEvent(frame: SseFrame): WsEvent | null {
  let eventName = frame.event?.trim() ?? '';
  const { payload, raw } = payloadFromData(frame.data);
  if (!eventName && typeof payload.event === 'string') {
    eventName = payload.event;
  }
  if (!eventName) {
    return null;
  }
  // SSE 标准 id 字段承载 Gateway 生成的 request_id；HTTP 模式下 data
  // 往往不重复携带该字段，必须保留它才能恢复 WS 帧的请求关联语义。
  const requestId = extractSseRequestId(
    raw,
    payload,
    isEnterprise() ? frame.id : undefined
  );
  // Lifecycle consumers attribute rounds from the payload. Only fill a missing
  // status identity: question/control request IDs have a separate meaning.
  const statusNeedsRequestId = eventName === 'chat.processing_status' && requestId &&
    !(typeof payload.request_id === 'string' && payload.request_id.trim());
  return {
    type: 'event',
    event: eventName,
    payload: statusNeedsRequestId ? { ...payload, request_id: requestId } : payload,
    ...(requestId ? { request_id: requestId } : {}),
  };
}

export function historyPageToEvents(page: unknown, sessionId?: string): WsEvent[] {
  if (!isRecord(page)) {
    return [];
  }
  const sid =
    (typeof page.session_id === 'string' && page.session_id) || sessionId || '';
  const events: WsEvent[] = [];
  const messages = Array.isArray(page.messages) ? page.messages : [];
  for (const message of messages) {
    events.push({
      type: 'event',
      event: 'history.message',
      payload: {
        session_id: sid,
        page_idx: page.page_idx,
        total_pages: page.total_pages,
        message,
      },
    });
  }
  events.push({
    type: 'event',
    event: 'history.message',
    payload: {
      session_id: sid,
      page_idx: page.page_idx,
      total_pages: page.total_pages,
      status: 'done',
    },
  });
  return events;
}

function isSseContentType(contentType: string | null | undefined): boolean {
  return Boolean(contentType && contentType.toLowerCase().includes('text/event-stream'));
}

/**
 * HTTP unary ``chat.interrupt`` 等待最终 ``interrupt_result``，而不只返回 ``accepted`` ACK。
 * 只在 Gateway 明确给出 ``event_type`` 时映射为 WS 事件，前端不伪造 success。
 */
export function interruptUnaryToEvents(payload: unknown, requestId?: string): WsEvent | null {
  if (!isRecord(payload) || payload.event_type !== 'chat.interrupt_result') {
    return null;
  }
  return {
    type: 'event',
    event: 'chat.interrupt_result',
    // Correlate the synthesized event with the HTTP interrupt request.
    ...(requestId ? { request_id: requestId } : {}),
    payload: { ...payload },
  };
}

function interruptIntentOf(payload: Record<string, unknown>): string {
  return typeof payload.intent === 'string' && payload.intent.trim()
    ? payload.intent.trim()
    : 'cancel';
}

function isHistorySseDone(payload: Record<string, unknown>): boolean {
  return typeof payload.status === 'string' && payload.status.trim().toLowerCase() === 'done';
}

export class WebHttpClient {
  static readonly slotChannel = 'jiuwenswarm:chat-http-slot';
  private state: WebConnectionState = 'idle';
  private handlers = new Map<string, Set<EventHandler>>();
  private stateHandlers = new Set<StateHandler>();
  private inflight = new Map<string, AbortController>();
  /** 仍在泵的 ``chat.send`` SSE，按 session 隔离；pause/resume 不碰。 */
  private sseInflight = new Map<string, {
    controller: AbortController;
    sessionId: string;
    permissionId?: string;
    teamApprovalCallId?: string;
    teamApprovalOwner?: string;
    teamInterruptId?: string;
    /** 服务端已就本流开始回应；此后中止不会被当成发送失败。 */
    accepted?: boolean;
  }>();
  /** 被后续 chat.send 顶掉、或为连接额度让位的 SSE，abort 后不得再发 interrupt / 不得当发送失败。 */
  private sseSuperseded = new Set<string>();
  /** Only a pending interrupt for the current turn may update its session. */
  private pendingInterrupts = new Map<string, string>();
  /** chat.send + awaitRuntimeAccepted：等本请求 SSE 上的 runtime.accepted / chat.error。 */
  private runtimeAckPending = new Map<string, RuntimeAckPending>();
  /** 企业版团队会话订阅。不进 sseInflight，chat.send 不会把它中止。 */
  private sessionLiveGeneration = 0;
  private sessionLive: { sessionId: string; controller: AbortController } | null = null;
  /** 最近一次订直播的会话，也就是前台会话。直播因等用户输入而关闭时它仍然有效。 */
  private foregroundSessionId = '';
  private connectAbort: AbortController | null = null;
  private reconnectTimer: number | null = null;
  private reconnectAttempts = 0;
  private manualClose = false;
  private connectPromise: Promise<void> | null = null;
  private lastConnectOptions: WebConnectOptions = {};
  private readonly nextRequestId = createRequestIdGenerator();
  private streamEventFilter: ((event: WsEvent) => boolean) | null = null;
  private pauseBufferHook: PauseBufferHook | null = null;
  private readonly sessionEventGate = createSessionEventGate((event) => {
    this.dispatchEventToHandlers(event);
  });

  getState(): WebConnectionState {
    return this.state;
  }

  getInflightCount(): number {
    return this.inflight.size;
  }

  onStateChange(handler: StateHandler): () => void {
    this.stateHandlers.add(handler);
    return () => {
      this.stateHandlers.delete(handler);
    };
  }

  /** 丢弃已 cancel 的 chat/context 流式事件（在 dispatch 前统一过滤） */
  setStreamEventFilter(filter: ((event: WsEvent) => boolean) | null): void {
    this.streamEventFilter = filter;
  }

  /** 暂停期间将流式输出写入暂存区，恢复后通过 replayBufferedEvent 回放 */
  setPauseBufferHook(hook: PauseBufferHook | null): void {
    this.pauseBufferHook = hook;
  }

  /** 回放暂存的事件——直接派发给 handler，绕过 filter 和 buffer */
  replayBufferedEvent(event: WsEvent): void {
    this.dispatchEventToHandlers(event);
  }

  on<TPayload = Record<string, unknown>>(
    eventName: string,
    handler: TypedEventHandler<TPayload>
  ): () => void {
    const set = this.handlers.get(eventName) ?? new Set<EventHandler>();
    const eventHandler = handler as EventHandler;
    set.add(eventHandler);
    this.handlers.set(eventName, set);
    return () => {
      const target = this.handlers.get(eventName);
      if (!target) {
        return;
      }
      target.delete(eventHandler);
      if (target.size === 0) {
        this.handlers.delete(eventName);
      }
    };
  }

  async connect(options: WebConnectOptions = {}): Promise<void> {
    if (this.state === 'ready') {
      return;
    }
    if (this.connectPromise) {
      return this.connectPromise;
    }

    this.lastConnectOptions = options;
    this.manualClose = false;
    this.updateState(this.reconnectAttempts > 0 ? 'reconnecting' : 'connecting');

    this.connectPromise = this.openConnection();
    return this.connectPromise;
  }

  async reconnect(reason = 'Auth changed'): Promise<void> {
    const options = this.lastConnectOptions;
    await this.disconnect(reason);
    await this.connect(options);
  }

  suspendSessionEvents(sessionId: string): () => void {
    return this.sessionEventGate.suspend(sessionId);
  }

  /** 丢弃已缓冲的会话事件，不再回放（用于账号切换后清理上一个账号的数据）。 */
  discardSessionEvents(sessionId: string): void {
    this.sessionEventGate.discard(sessionId);
  }

  disconnect(_reason = 'User disconnect'): Promise<void> {
    this.manualClose = true;
    this.clearReconnectTimer();
    this.connectAbort?.abort();
    this.connectAbort = null;
    this.rejectAllRuntimeAckPending(
      this.createWebError(i18n.t('network.connectionUnavailable'), 'WS_CLOSED', undefined, true)
    );
    this.closeSessionLive();
    this.abortInflight();
    this.connectPromise = null;
    this.updateState('closed');
    return Promise.resolve();
  }

  async request<T = unknown>(
    method: string,
    params?: Record<string, unknown>,
    options: WebRequestOptions = {}
  ): Promise<T> {
    const bindParams = requestParamBinder(method);
    await this.ensureReady();
    if (this.state !== 'ready') {
      throw this.createWebError(
        i18n.t('network.connectionUnavailable'),
        'WS_NOT_READY',
        undefined,
        true
      );
    }

    const requestId = this.generateRequestId();
    options.onRequestId?.(requestId);
    const snapshotSessionId = method === 'session.get_metadata' ? pickHeaderString(params?.session_id) : undefined;
    const snapshotRuntime = snapshotSessionId ? useChatStore.getState().getRuntime(snapshotSessionId) : undefined;
    const snapshotRevision = snapshotRuntime?.turnRevision ?? 0;
    const snapshotSettlement = snapshotRuntime?.interruptSettledEpoch ?? null;
    const requestParams = withSwarmChatSurface(method, withExpertUiLanguage(method, params));
    let assembled;
    try {
      assembled = assembleWebRest(method, bindParams(requestParams), getGatewayHttpBase());
    } catch (error) {
      if (error instanceof RestAssemblyError) {
        throw this.createWebError(error.message, 'BAD_REQUEST', requestId, false);
      }
      throw error;
    }
    if (!assembled) {
      const error = this.createWebError(i18n.t('network.requestFailed'), 'METHOD_NOT_FOUND', requestId);
      error.httpRouteMissing = true;
      throw error;
    }
    if (method === 'chat.user_answer' && options.awaitUserAnswerResult === true) {
      assembled.query = { ...assembled.query, wait_for_result: 'true' };
    }

    const resumeSameReply = isEnterprise()
      && method === 'chat.send'
      && typeof params?.query === 'string'
      && params.query.trim() === '';
    const permissionResume = resumeSameReply && params?.source === 'permission_interrupt'
      && !isSteerSessionInputParams(params);
    const controller = new AbortController();
    this.inflight.set(requestId, controller);
    const timeoutMs = options.timeoutMs ?? getDefaultRequestTimeoutMs();
    const awaitRuntimeAccepted =
      options.awaitRuntimeAccepted === true && assembled.kind === 'sse';
    const timeoutId = window.setTimeout(() => {
      if (awaitRuntimeAccepted) {
        this.rejectRuntimeAckPending(
          requestId,
          this.createWebError(i18n.t('network.requestTimeout'), 'REQUEST_TIMEOUT', requestId, true)
        );
      }
      controller.abort();
    }, timeoutMs);

    const onAbort = () => {
      if (awaitRuntimeAccepted) {
        this.rejectRuntimeAckPending(
          requestId,
          this.createWebError(i18n.t('network.requestAborted'), 'REQUEST_ABORTED', requestId, false)
        );
      }
      controller.abort();
    };
    if (options.signal) {
      if (options.signal.aborted) {
        window.clearTimeout(timeoutId);
        this.inflight.delete(requestId);
        throw this.createWebError(
          i18n.t('network.requestAborted'),
          'REQUEST_ABORTED',
          requestId,
          false
        );
      }
      options.signal.addEventListener('abort', onAbort, { once: true });
    }

    try {
      const chatSessionId = pickHeaderString(params?.session_id);
      if (assembled.kind === 'sse') {
        // STEER 是注入父 execution 的短回执：Gateway 不会取消父流，正文仍从父
        // SSE 下发。若此处 abort 同 session 旧 SSE，父连接被掐掉 → 实时无输出、
        // processing_status(false) 也丢，UI 一直「执行中」（刷新 history 才有字）。
        if (!isSteerSessionInputParams(params) && !resumeSameReply) {
          if (chatSessionId) this.pendingInterrupts.delete(chatSessionId);
          this.abortSseInflight({ exceptRequestId: requestId, sessionId: chatSessionId });
        }
        this.sseInflight.set(requestId, {
          controller,
          sessionId: chatSessionId ?? '',
        });
        this.yieldBackgroundReplyStreams(chatSessionId);
      }
      if (method === 'chat.interrupt' && chatSessionId) {
        this.pendingInterrupts.set(chatSessionId, requestId);
      }
      const assetPublishing = method.startsWith('assets.publish.') || method === 'marketplace.auth_mode';
      const identityParams = options.publishSessionId && method.startsWith('assets.publish.')
        ? { ...params, session_id: options.publishSessionId }
        : params ?? {};
      const headers: Record<string, string> = {
        ...this.identityHeaders(requestId, identityParams, !assetPublishing),
        Accept: assembled.kind === 'unary' ? 'application/json' : 'text/event-stream',
      };
      if (assembled.jsonBody) {
        headers['Content-Type'] = 'application/json';
      }
      if (method === 'history.get' || method === 'session.get_metadata' || method === 'chat.interrupt') {
        console.info('[WebHttpClient] request.sent', JSON.stringify({
          transport: 'http', session_id: chatSessionId, request_id: requestId, method,
          cursor: params?.cursor, has_resume: Boolean(params?.runtime_resume),
          target_request_id: params?.target_request_id, target_team_id: params?.target_team_id,
          intent: params?.intent,
        }));
      }
      // A queued POST cannot reach the gateway while other tabs hold all HTTP/1.1 slots.
      // Send no session data. Only idle listeners in other tabs can yield their connection.
      const notify = method === 'chat.send' && isEnterprise() && typeof window.BroadcastChannel === 'function'
        ? window.setTimeout(() => {
          const channel = new window.BroadcastChannel(WebHttpClient.slotChannel);
          channel.postMessage('yield');
          channel.close();
        }, 500) : undefined;
      const response = await this.authenticatedFetch(appendQuery(assembled.url, assembled.query), {
        method: assembled.verb,
        headers,
        body: assembled.jsonBody ? JSON.stringify(assembled.jsonBody) : undefined,
        signal: controller.signal,
      }).finally(() => window.clearTimeout(notify));

      if (assembled.kind === 'sse' || assembled.kind === 'history-stream') {
        if (isSseContentType(response.headers.get('content-type'))) {
          if (!response.ok) {
            window.clearTimeout(timeoutId);
            const unwrapped = unwrapHttpUnary(await this.readJson(response), response.status);
            throw this.createWebError(
              unwrapped.ok ? i18n.t('network.requestFailed') : unwrapped.message,
              unwrapped.ok ? 'HTTP_ERROR' : unwrapped.code,
              requestId,
              response.status >= 500
            );
          }
          const accepted = {
            accepted: true,
            session_id: typeof params?.session_id === 'string' ? params.session_id : undefined,
            ...(assembled.kind === 'history-stream' && params?.page_idx !== undefined
              ? { page_idx: params.page_idx }
              : {}),
          };
          // Register before pump so the first frames cannot race past the waiter.
          const runtimeAck = awaitRuntimeAccepted
            ? this.createRuntimeAckPromise<T>(requestId, timeoutId)
            : null;
          void this.pumpSse(
            response,
            requestId,
            assembled.kind,
            controller,
            chatSessionId,
            permissionResume ? pickHeaderString(params?.interrupt_id) : undefined,
            permissionResume && !awaitRuntimeAccepted && isTeamAgentMode(pickHeaderString(params?.mode))
              ? pickHeaderString(params?.request_id) : undefined,
            options.teamApprovalOwner,
          );
          if (runtimeAck) {
            return runtimeAck;
          }
          window.clearTimeout(timeoutId);
          return accepted as T;
        }
        window.clearTimeout(timeoutId);
        if (assembled.kind === 'history-stream') {
          const page = await this.readUnaryPayload(response, requestId);
          const sessionId = typeof params?.session_id === 'string' ? params.session_id : undefined;
          for (const event of historyPageToEvents(page, sessionId)) {
            this.dispatchEvent(event);
          }
          this.inflight.delete(requestId);
          return page as T;
        }
      }

      window.clearTimeout(timeoutId);
      if (method === 'marketplace.auth_mode' && response.status === 404) {
        throw this.createWebError(i18n.t('network.requestFailed'), 'METHOD_NOT_FOUND', requestId);
      }
      const payload = await this.readUnaryPayload(response, requestId);
      this.inflight.delete(requestId);
      // chat.send 在拿到响应前已登记 sseInflight。非 SSE 响应走 unary 时
      // 不会进入 pumpSse，必须在这里卸下，否则后续 abortSseInflight 会把
      // 该 id 永久留在 sseSuperseded。
      this.sseInflight.delete(requestId);
      const canPublishSnapshot = !controller.signal.aborted && this.state === 'ready';
      // A team can keep running while one or more members await approval. Replay
      // only outstanding challenges from this session, never historical questions.
      if (method === 'team.snapshot' && canPublishSnapshot && isEnterprise() && isRecord(payload)) {
        const sessionId = pickHeaderString(params?.session_id);
        const cards = [
          ...(Array.isArray(payload.pending_skill_approvals) ? payload.pending_skill_approvals : []),
          ...(Array.isArray(payload.pending_tool_approvals) ? payload.pending_tool_approvals : []),
        ];
        for (const item of cards) {
          if (!sessionId || item?.source !== 'permission_interrupt' || !item.request_id || !item.interrupt_id) continue;
          const skill = item.kind === 'skill_authorization' && item.skill_approval_card?.kind === 'skill_approval';
          const tool = item.kind === 'permission' && !item.skill_approval_card && Array.isArray(item.questions)
            && item.questions.length && item.questions.every((q: unknown) => isRecord(q) && !('card_id' in q));
          if (skill || tool) {
            this.dispatchEvent({ type: 'event', event: 'chat.ask_user_question', payload: { ...item, session_id: sessionId } });
          }
        }
      }
      if (snapshotSessionId && !options.skipExecutionRecovery && canPublishSnapshot && isRecord(payload)) {
        if (isRecord(payload.runtime)) {
          this.dispatchEvent({
            type: 'event', event: 'runtime.snapshot',
            payload: {
              ...payload.runtime, session_id: snapshotSessionId,
              runtime_recovery_revision: snapshotRevision,
              runtime_recovery_settlement: snapshotSettlement,
              preserve_committed_revision: options.preserveCommittedRevision === true,
            },
          });
        }
      }
      if (method === 'chat.interrupt') {
        const event = interruptUnaryToEvents(payload, requestId);
        if (event && chatSessionId && this.pendingInterrupts.get(chatSessionId) === requestId) {
          event.payload.session_id ??= chatSessionId;
          this.dispatchEvent(event);
          if (event.payload.success === true && interruptIntentOf(event.payload) === 'cancel') {
            this.abortSseInflight({
              sessionId:
                pickHeaderString(event.payload.session_id) ??
                pickHeaderString(params?.session_id),
            });
          }
        }
      }
      return payload as T;
    } catch (error) {
      window.clearTimeout(timeoutId);
      this.rejectRuntimeAckPending(
        requestId,
        error instanceof Error ? error : this.asWebError(error, requestId, true)
      );
      this.inflight.delete(requestId);
      this.sseInflight.delete(requestId);
      if (this.sseSuperseded.delete(requestId)) {
        // 新 chat.send 只中止浏览器读旧 SSE，Agent 侧由 Gateway new_chat_send 取消。
        return {
          accepted: true,
          session_id: typeof params?.session_id === 'string' ? params.session_id : undefined,
        } as T;
      }
      if (options.signal?.aborted) {
        if (
          !permissionResume &&
          assembled.kind === 'sse' &&
          typeof params?.session_id === 'string' &&
          !shouldSkipEnterpriseAutoInterrupt()
        ) {
          void this.interruptChat(params.session_id);
        }
        throw this.createWebError(
          i18n.t('network.requestAborted'),
          'REQUEST_ABORTED',
          requestId,
          false
        );
      }
      if (error instanceof DOMException && error.name === 'AbortError') {
        // An approval may have timed out in the browser queue. Never cancel the waiting task on its behalf.
        if (
          !permissionResume &&
          assembled.kind === 'sse' &&
          typeof params?.session_id === 'string' &&
          !shouldSkipEnterpriseAutoInterrupt()
        ) {
          void this.interruptChat(params.session_id);
        }
        throw this.createWebError(
          i18n.t('network.requestTimeout'),
          'REQUEST_TIMEOUT',
          requestId,
          true
        );
      }
      throw this.asWebError(error, requestId, true);
    } finally {
      const sessionId = pickHeaderString(params?.session_id);
      if (sessionId && this.pendingInterrupts.get(sessionId) === requestId) {
        this.pendingInterrupts.delete(sessionId);
      }
      options.signal?.removeEventListener('abort', onAbort);
    }
  }

  async sendFireAndForget(
    _method: string,
    _params?: Record<string, unknown>,
    _options: { isStream?: boolean } = {}
  ): Promise<void> {
    throw this.createWebError(
      i18n.t('network.requestFailed'),
      'METHOD_NOT_FOUND',
      undefined,
      false
    );
  }

  private async ensureReady(): Promise<void> {
    if (this.state === 'ready') {
      return;
    }
    await this.connect(this.lastConnectOptions);
  }

  private async openConnection(): Promise<void> {
    const requestId = this.generateRequestId();
    this.connectAbort = new AbortController();
    const url = `${getGatewayHttpBase().replace(/\/+$/, '')}/connection/status`;
    try {
      const response = await this.authenticatedFetch(url, {
        method: 'GET',
        headers: this.identityHeaders(requestId, {}),
        signal: this.connectAbort.signal,
      });
      const unwrapped = unwrapHttpUnary(await this.readJson(response), response.status);
      if (!unwrapped.ok) {
        throw this.createWebError(
          unwrapped.message,
          unwrapped.code ?? (response.status >= 500 ? 'HTTP_ERROR' : 'WS_ERROR'),
          unwrapped.requestId ?? requestId,
          response.status >= 500 || !response.ok
        );
      }
      this.reconnectAttempts = 0;
      this.updateState('ready');
      this.dispatchEvent({
        type: 'event',
        event: 'connection.ack',
        payload: isRecord(unwrapped.payload) ? { ...unwrapped.payload } : {},
      });
    } catch (error) {
      if (this.state !== 'ready') {
        this.updateState('closed');
      }
      if (!this.manualClose) {
        this.scheduleReconnect();
      }
      throw this.asWebError(error, requestId, true);
    } finally {
      this.connectAbort = null;
      this.connectPromise = null;
    }
  }

  private async pumpSse(
    response: Response,
    requestId: string,
    kind: 'sse' | 'history-stream',
    controller: AbortController,
    sessionId?: string,
    resumedPermissionId?: string,
    teamApprovalCallId?: string,
    teamApprovalOwner?: string,
  ): Promise<void> {
    const reader = response.body?.getReader();
    if (!reader) {
      this.inflight.delete(requestId);
      this.sseInflight.delete(requestId);
      return;
    }
    if (kind === 'sse') {
      this.sseInflight.set(requestId, {
        controller,
        sessionId: sessionId ?? this.sseInflight.get(requestId)?.sessionId ?? '',
        teamApprovalCallId,
        teamApprovalOwner,
        teamInterruptId: resumedPermissionId,
      });
    }
    const decoder = new TextDecoder();
    let buffer = '';
    let sawChatError = false;
    let sawTaskEnd = false;
    let sawOverflow = false;
    let readAborted = false;
    const dispatchFrame = (frame: SseFrame): boolean => {
      const event = sseFrameToWsEvent(frame);
      if (!event) return false;
      // 网关会在新 SSE 上重放旧请求的结束帧。和网关一致，只允许本流自己的
      // 非 idle 结束帧关闭当前回复，否则下一轮审批的执行回执会被丢弃。
      if (kind === 'sse' && isEnterprise() && event.event === 'chat.processing_status'
        && event.payload.is_processing === false && event.payload.idle !== true) {
        const owner = pickHeaderString(event.payload.request_id);
        const streamId = pickHeaderString(frame.id);
        if (owner && streamId && owner !== streamId) return false;
      }
      // 溢出帧若带了 request_id，只允许本流自己的溢出结束泵流。
      // Gateway 当前溢出帧不带 request_id，缺省仍按本流出站错误处理。
      if (kind === 'sse' && isEnterprise() && isSseOutboundOverflow(event)) {
        const owner = pickHeaderString(event.payload.request_id);
        const streamId = pickHeaderString(frame.id) || requestId;
        if (owner && streamId && owner !== streamId) return false;
      }
      // Keep overlapping streams until their matching continuation actually executes.
      if (resumedPermissionId && (event.event === 'chat.tool_call' || event.event === 'chat.tool_result'
        || event.event === 'chat.ask_user_question' || event.event === 'chat.final')) {
        this.abortSseInflight({ exceptRequestId: requestId, sessionId, permissionId: resumedPermissionId });
        resumedPermissionId = undefined;
      }
      let waitingForPermission = false;
      if (kind === 'sse' && event.event === 'chat.ask_user_question'
        && event.payload.source === 'permission_interrupt' && isEnterprise()) {
        const stream = this.sseInflight.get(requestId);
        const permissionId = pickHeaderString(event.payload.interrupt_id);
        if (stream) stream.permissionId = permissionId;
        // A suspended root interaction resumes on a new POST. Release only its reader after dispatch.
        // Smart approvals can share a running stream with other cards and must keep listening.
        waitingForPermission = !!permissionId && !!sessionId && event.payload.session_id === sessionId
          && !!pickHeaderString(event.payload.request_id) && Array.isArray(event.payload.questions)
          && permissionQuestionKind(event.payload.questions) === 'legacy';
      }
      sawChatError ||= event.event === 'chat.error';
      // Dispatch before resolving awaitRuntimeAccepted so receipt handlers settle
      // synchronously ahead of the request() microtask (avoids delivery-less bubbles).
      this.dispatchEvent(event);
      this.resolveRuntimeAckPending(event, requestId);
      const stream = this.sseInflight.get(requestId);
      if (stream && stream.accepted !== true && !this.runtimeAckPending.has(requestId)) {
        stream.accepted = true;
      }
      // processing_status(false) 或 STEER 短回执终态都算「正常结束」：
      // 后者必须抬 sawTaskEnd，否则 finally 会误判异常 EOF 并 interrupt(cancel) 父任务。
      sawOverflow ||= isSseOutboundOverflow(event);
      sawTaskEnd ||= waitingForPermission ||
        (event.event === 'chat.processing_status' && event.payload.is_processing === false) ||
        isSteerReceiptSseTerminal(event) ||
        sawOverflow;
      return kind === 'sse' ? waitingForPermission || isChatSseTerminal(event) : isHistorySseDone(event.payload);
    };
    try {
      while (!controller.signal.aborted) {
        const { done, value } = await reader.read();
        if (controller.signal.aborted || this.sseSuperseded.has(requestId)) return;
        if (done) {
          break;
        }
        buffer += decoder.decode(value, { stream: true });
        const consumed = consumeSseBuffer(buffer);
        buffer = consumed.rest;
        for (const frame of consumed.frames) {
          if (controller.signal.aborted || this.sseSuperseded.has(requestId)) return;
          if (dispatchFrame(frame)) {
            await reader.cancel().catch(() => undefined);
            return;
          }
        }
      }
      if (buffer.trim()) {
        for (const frame of consumeSseBuffer(`${buffer}\n\n`).frames) {
          if (controller.signal.aborted || this.sseSuperseded.has(requestId)) return;
          if (dispatchFrame(frame)) return;
        }
      }
    } catch (error) {
      readAborted = error instanceof Error && error.name === 'AbortError';
      if (!readAborted && !controller.signal.aborted && !this.sseSuperseded.has(requestId)) {
        console.warn('[WebHttpClient] SSE read/dispatch failed', requestId, error);
      }
    } finally {
      try {
        // 异常 EOF（gateway pod 被删、链路重置、错误流无终态）时本地收尾。
        // 主动 abort / 被新 chat.send 顶替 / STEER 短回执正常结束（sawTaskEnd）
        // 仍由对应路径处理，这里不 settle、不 interrupt。
        // 刷新/关页时浏览器常直接把 SSE 收成 done（不抛 AbortError、也不 abort
        // 我们的 AbortController），会误走本分支；卸载时只跳过 cancel，本地
        // processing_status(false) 仍派发，避免页仍存活时会话卡在「执行中」。
        if (
          kind === 'sse' &&
          isEnterprise() &&
          !sawTaskEnd &&
          sessionId &&
          !readAborted &&
          !controller.signal.aborted &&
          !this.sseSuperseded.has(requestId)
        ) {
          // Register the receipt before the idle event can start a queued turn.
          // 宏任务再发 cancel：刷新时 beforeunload 通常先于 timer；卸载后 timer
          // 常被取消。interruptChat 入口仍会再判 pageUnloading。
          // A rejected answer may be from an old tab. Until this stream actually resumes,
          // it does not own the session's current turn and must never cancel it.
          if (!resumedPermissionId && !shouldSkipEnterpriseAutoInterrupt()) {
            window.setTimeout(() => {
              void this.interruptChat(sessionId);
            }, 0);
          }
          // 回复流已接通后又异常断开时补一条错误气泡。刷新/关页不提示；
          // 尚未 runtime.accepted 时由 sendMessage 的失败分支提示，避免两条。
          // 已有 chat.error 时不再补。必须先于 processing_status(false)，
          // 这样收尾不会清掉本轮失败标记。
          if (
            !sawChatError &&
            !shouldSkipEnterpriseAutoInterrupt() &&
            !this.runtimeAckPending.has(requestId)
          ) {
            this.dispatchEvent({
              type: 'event',
              event: 'chat.error',
              request_id: requestId,
              payload: {
                session_id: sessionId,
                request_id: requestId,
                error: i18n.t('network.connectionClosed'),
                code: 'HTTP_ABNORMAL_EOF',
              },
            });
          }
          this.dispatchEvent({
            type: 'event',
            event: 'chat.processing_status',
            // Top-level request_id matches SSE frame id semantics so request
            // filters (and awaitRuntimeAccepted correlation) see the same id.
            request_id: requestId,
            payload: {
              session_id: sessionId,
              request_id: requestId,
              is_processing: false,
              source: sawChatError ? 'http_error_eof' : 'http_abnormal_eof',
            },
          } as WsEvent);
        }
      } catch (error) {
        console.warn('[WebHttpClient] Failed to settle errored SSE', requestId, error);
      } finally {
        if (sawOverflow && sessionId) {
          this.refreshSessionStateAfterOverflow(sessionId);
        }
        this.rejectRuntimeAckPending(
          requestId,
          this.createWebError(
            i18n.t('network.requestFailed'),
            this.sseSuperseded.has(requestId)
              ? 'REQUEST_ABORTED'
              : readAborted || controller.signal.aborted
                ? 'REQUEST_ABORTED'
                : 'SESSION_INPUT_DELIVERY_UNKNOWN',
            requestId,
            true
          )
        );
        this.inflight.delete(requestId);
        this.sseInflight.delete(requestId);
        this.sseSuperseded.delete(requestId);
      }
    }
  }

  /** 溢出后向 Front 取已提交快照。忙闲只跟快照走，不在本地编造结束状态。 */
  private refreshSessionStateAfterOverflow(sessionId: string): void {
    if (!sessionId || this.state !== 'ready') {
      return;
    }
    void this.request(
      'session.get_metadata',
      { session_id: sessionId },
      { preserveCommittedRevision: true },
    ).catch((error) => {
      console.warn('[WebHttpClient] overflow metadata refresh failed', sessionId, error);
    });
  }

  /** 仅用于 SSE 异常收口的自动 cancel；用户点暂停/停止走 request('chat.interrupt')。 */
  private async interruptChat(sessionId: string): Promise<void> {
    // 企业版刷新/关页：所有自动 cancel 入口在此统一短路（含 pumpSse 异常 EOF）。
    if (shouldSkipEnterpriseAutoInterrupt()) {
      return;
    }
    const requestId = this.generateRequestId();
    this.pendingInterrupts.set(sessionId, requestId);
    try {
      const assembled = assembleWebRest(
        'chat.interrupt',
        { session_id: sessionId, intent: 'cancel' },
        getGatewayHttpBase()
      );
      if (!assembled) {
        return;
      }
      const response = await this.authenticatedFetch(appendQuery(assembled.url, assembled.query), {
        method: assembled.verb,
        headers: {
          ...this.identityHeaders(requestId, { session_id: sessionId }),
          'Content-Type': 'application/json',
        },
        body: JSON.stringify(assembled.jsonBody ?? { intent: 'cancel' }),
      });
      const payload = await this.readUnaryPayload(response, requestId);
      const event = interruptUnaryToEvents(payload, requestId);
      if (event && this.pendingInterrupts.get(sessionId) === requestId) {
        event.payload.session_id ??= sessionId;
        this.dispatchEvent(event);
      }
    } catch {
      // 打断失败不掩盖本次 abort
    } finally {
      if (this.pendingInterrupts.get(sessionId) === requestId) {
        this.pendingInterrupts.delete(sessionId);
      }
    }
  }

  private async readUnaryPayload(response: Response, requestId: string): Promise<unknown> {
    const unwrapped = unwrapHttpUnary(await this.readJson(response), response.status);
    if (!unwrapped.ok) {
      const error = this.createWebError(
        unwrapped.message,
        unwrapped.code ?? (response.status >= 500 ? 'HTTP_ERROR' : undefined),
        unwrapped.requestId ?? requestId,
        this.isRetriableCode(unwrapped.code) || response.status >= 500
      );
      if (unwrapped.details) {
        error.payload = unwrapped.details;
      }
      throw error;
    }
    if (!response.ok && response.status >= 400 && response.status !== 201) {
      throw this.createWebError(
        i18n.t('network.requestFailed'),
        response.status >= 500 ? 'HTTP_ERROR' : 'BAD_REQUEST',
        requestId,
        response.status >= 500
      );
    }
    return unwrapped.payload;
  }

  private async readJson(response: Response): Promise<unknown> {
    const contentType = response.headers.get('content-type') || '';
    const text = await response.text();
    // 接口请求收到 HTML 响应（如门户登录页或反向代理错误页）说明代理未命中后端，
    // 直接返回结构化错误，避免后续 JSON.parse 抛出难以定位的语法错误。
    if (
      contentType.includes('text/html') ||
      text.trim().startsWith('<!doctype') ||
      text.trim().startsWith('<html')
    ) {
      return {
        ok: false,
        error: {
          code: 'PROXY_ROUTING_ERROR',
          message: i18n.t('network.proxyRoutingError', { status: response.status }),
        },
      };
    }
    if (!text.trim()) {
      return {};
    }
    try {
      return JSON.parse(text) as unknown;
    } catch {
      return { ok: false, error: { code: 'HTTP_ERROR', message: text.slice(0, 200) } };
    }
  }

  private identityHeaders(
    requestId: string,
    params: Record<string, unknown>,
    includeFederationToken = true,
  ): Record<string, string> {
    return buildRuntimeIdentityHeaders(requestId, params, undefined, includeFederationToken);
  }

  private authenticatedFetch(input: RequestInfo | URL, init: RequestInit): Promise<Response> {
    if (isEnterprise() && !isLoginAuthSimulateEnabled() && hasManagerSessionCredentials()) {
      // 保留外部透传的 Authorization；只有 Manager 自己的 token 才走刷新包装器。
      // 该分支仅在部署通过 REQUEST_EXT_FIELDS 启用 Authorization 透传时触达
      // （宿主 token 经 ext.Authorization 进入请求头）；出厂空注册表下走不到，
      // 属部署契约休眠路径，勿当死代码删除。
      const headers = new Headers(init.headers);
      const authorization = headers.get('Authorization');
      const accessToken = getManagerAccessToken();
      if (authorization && authorization !== (accessToken ? `Bearer ${accessToken}` : null)) {
        return fetch(input, init);
      }
      return managerAuthenticatedFetch(input, init);
    }
    return fetch(input, init);
  }

  /** 企业版团队页订上这个会话。同一会话已在订就不动。 */
  ensureSessionLive(sessionId: string): void {
    this.foregroundSessionId = sessionId;
    const current = this.sessionLive;
    if (current && current.sessionId === sessionId && !current.controller.signal.aborted) {
      return;
    }
    this.closeSessionLive();
    const generation = ++this.sessionLiveGeneration;
    const controller = new AbortController();
    this.sessionLive = { sessionId, controller };
    setTeamSessionLive(sessionId, false);
    void this.pumpSessionLive(sessionId, controller, generation);
  }

  closeSessionLive(): void {
    this.sessionLiveGeneration += 1;
    this.sessionLive?.controller.abort();
    this.sessionLive = null;
    setTeamSessionLive('', false);
  }

  private async pumpSessionLive(
    sessionId: string,
    controller: AbortController,
    generation: number,
  ): Promise<void> {
    const url = joinGatewayUrl(
      getGatewayHttpBase(),
      `/sessions/${encodeURIComponent(sessionId)}/live`,
    );
    let receivedCronFrame = false;
    while (!controller.signal.aborted && generation === this.sessionLiveGeneration) {
      const resuming = receivedCronFrame;
      const requestId = this.generateRequestId();
      let latestProcessing: boolean | null = null;
      try {
        const response = await this.authenticatedFetch(url, {
          method: 'GET',
          headers: {
            ...this.identityHeaders(requestId, { session_id: sessionId }),
            Accept: 'text/event-stream',
          },
          signal: controller.signal,
        });
        if (controller.signal.aborted || generation !== this.sessionLiveGeneration) return;
        if (!response.ok || !response.body) {
          throw new Error('session live failed');
        }
        setTeamSessionLive(sessionId, true);
        // 订上或重连时用服务端 is_processing 校正本地标志。切走会漏掉
        // processing_status，工具仍在跑时应保持 true，回答结束后才变 false。
        let checkedHistory = false;
        const recovery = this.recoverSessionLive(sessionId, controller, generation).catch(() => false);
        const reader = response.body.getReader();
        const decoder = new TextDecoder();
        let buffer = '';
        while (!controller.signal.aborted && generation === this.sessionLiveGeneration) {
          const { done, value } = await reader.read();
          if (done) break;
          buffer += decoder.decode(value, { stream: true });
          const consumed = consumeSseBuffer(buffer);
          buffer = consumed.rest;
          for (const frame of consumed.frames) {
            const event = sseFrameToWsEvent(frame);
            if (!event) continue;
            if (event.payload.cron_session_stream === true) {
              if (!resuming && !checkedHistory && event.payload.live_replay === true) {
                checkedHistory = true;
                const recovered = await recovery;
                // Refresh restores history even when metadata does not ask for it.
                // Wait through that restore before classifying the replay.
                const restoring = Boolean(useChatStore.getState().getRuntime(sessionId)?.isLoadingHistory);
                if (recovered || restoring) await waitForCronHistory(sessionId, controller.signal);
                if (controller.signal.aborted || generation !== this.sessionLiveGeneration) return;
              }
              const decision = classifyCronLiveEvent(sessionId, event, resuming);
              if (decision === 'ignored') continue;
              receivedCronFrame = true;
              if (decision === 'duplicate') continue;
            }
            if (
              event.event === 'chat.processing_status' &&
              typeof event.payload?.is_processing === 'boolean'
            ) {
              latestProcessing = event.payload.is_processing;
            }
            this.dispatchEvent(event);
            this.releaseTeamApprovalReader(sessionId, event);
          }
        }
      } catch {
        if (controller.signal.aborted || generation !== this.sessionLiveGeneration) return;
      }
      if (controller.signal.aborted || generation !== this.sessionLiveGeneration) return;
      setTeamSessionLive(sessionId, false);
      // 仅在 live 上已明确收到 idle 时灭灯。重连/刷新时 latest 常为 null，
      // 若此处灭灯会盖掉 metadata 恢复的 isProcessing，暂停键变灰且成员过程挂不上。
      if (latestProcessing === false) {
        turnOffLiveLamp(sessionId);
      }
      await new Promise((resolve) => window.setTimeout(resolve, 1000));
    }
  }

  private async recoverSessionLive(
    sessionId: string,
    controller: AbortController,
    generation: number,
  ): Promise<boolean | void> {
    let latest: Record<string, unknown> | null = null;
    for (let attempt = 0; attempt < 3; attempt += 1) {
      if (controller.signal.aborted || generation !== this.sessionLiveGeneration) return;
      const metadata = await this.request<Record<string, unknown>>(
        'session.get_metadata', { session_id: sessionId }, { signal: controller.signal },
      );
      latest = isRecord(metadata) ? metadata : null;
      const runtime = latest ? latest.runtime : undefined;
      if (!isRecord(runtime) || runtime.recovery_pending !== true) break;
      if (attempt < 2) await new Promise((resolve) => window.setTimeout(resolve, 300));
    }
    if (controller.signal.aborted || generation !== this.sessionLiveGeneration) return;
    // request() already published the authoritative runtime.snapshot. After a
    // reload the original reply stream belongs to the previous page. Reuse the
    // WebSocket history queue so it loads the saved answer once the turn settles.
    const runtime = latest?.runtime;
    if (!isRecord(runtime) || runtime.recovery_pending === true) return;
    if (runtime.history_required !== true && runtime.is_processing !== true) return;
    for (const stream of this.sseInflight.values()) {
      if (stream.sessionId === sessionId && !stream.controller.signal.aborted) return;
    }
    // On reload, only the current worker's outstanding controls can restore an approval.
    // History can also contain questions that have already been answered.
    if (isEnterprise() && runtime.execution_state === 'waiting_for_control' && runtime.execution_id
      && Array.isArray(runtime.dispatches)) {
      for (const dispatch of runtime.dispatches) {
        if (!Array.isArray(dispatch?.pending_interactions)) continue;
        for (const item of dispatch.pending_interactions) {
          if (item?.event_type === 'chat.ask_user_question' && item.source === 'permission_interrupt'
            && item.execution_id === runtime.execution_id && item.request_id && item.interrupt_id
            && permissionQuestionKind(item.questions) === 'legacy') {
            this.dispatchEvent({ type: 'event', event: item.event_type, payload: { ...item, session_id: sessionId } });
          }
        }
      }
    }
    this.dispatchEvent({
      type: 'event',
      event: 'runtime.history_required',
      payload: { session_id: sessionId },
    });
    return runtime.execution_state === 'succeeded' && runtime.is_processing === false &&
      typeof runtime.revision === 'number' && Number.isSafeInteger(runtime.revision) && runtime.revision > 0;
  }

  /** 把定时任务监听流上的帧送进现有 chat.* 处理。 */
  injectEvent(event: WsEvent): void {
    this.dispatchEvent(event);
  }

  private dispatchEvent(event: WsEvent): void {
    if (this.streamEventFilter && !this.streamEventFilter(event)) {
      return;
    }
    const hook = this.pauseBufferHook;
    if (hook?.isActive()) {
      // 企业版错误与终态按序回放；恢复时不能只剩 final 而丢失失败收尾。
      if (
        isEnterprise() &&
        (event.event === 'chat.error' || (event.event === 'chat.processing_status' && event.payload.is_processing === false))
      ) {
        hook.onBuffer(event);
        return;
      }
      if (event.event === 'chat.processing_status') {
        return;
      }
      if (PAUSABLE_STREAM_EVENTS.has(event.event)) {
        hook.onBuffer(event);
        return;
      }
    }
    this.sessionEventGate.dispatch(event);
  }

  private dispatchEventToHandlers(event: WsEvent): void {
    const handlers = this.handlers.get(event.event);
    if (!handlers || handlers.size === 0) {
      return;
    }
    handlers.forEach((handler) => {
      handler(event);
    });
  }

  private scheduleReconnect(): void {
    this.clearReconnectTimer();
    this.reconnectAttempts += 1;
    this.updateState('reconnecting');
    const delay =
      this.reconnectAttempts <= MAX_RECONNECT_ATTEMPTS
        ? Math.min(1000 * 2 ** (this.reconnectAttempts - 1), 30000)
        : 2000;
    this.reconnectTimer = window.setTimeout(() => {
      void this.connect(this.lastConnectOptions);
    }, delay);
  }

  private clearReconnectTimer(): void {
    if (this.reconnectTimer !== null) {
      window.clearTimeout(this.reconnectTimer);
      this.reconnectTimer = null;
    }
  }

  private createRuntimeAckPromise<T>(requestId: string, timeoutId: number): Promise<T> {
    return new Promise<T>((resolve, reject) => {
      this.runtimeAckPending.set(requestId, {
        resolve: (value) => {
          window.clearTimeout(timeoutId);
          this.runtimeAckPending.delete(requestId);
          resolve(value as T);
        },
        reject: (reason) => {
          window.clearTimeout(timeoutId);
          this.runtimeAckPending.delete(requestId);
          reject(reason);
        },
      });
    });
  }

  private eventRequestId(event: WsEvent): string | undefined {
    if (typeof event.payload.request_id === 'string' && event.payload.request_id) {
      return event.payload.request_id;
    }
    const top = (event as WsEvent & { request_id?: unknown }).request_id;
    return typeof top === 'string' && top ? top : undefined;
  }

  /** Resolve awaitRuntimeAccepted after handlers have seen the admission event. */
  private resolveRuntimeAckPending(event: WsEvent, pumpRequestId: string): void {
    if (event.event !== 'runtime.accepted' && event.event !== 'chat.error') {
      return;
    }
    const eventId = this.eventRequestId(event);
    // Prefer payload/top-level id; fall back to this SSE's client request id when
    // Gateway only stamped the frame id (already folded into event.request_id).
    const pendingId =
      (eventId && this.runtimeAckPending.has(eventId) ? eventId : undefined) ??
      (this.runtimeAckPending.has(pumpRequestId) ? pumpRequestId : undefined);
    if (!pendingId) {
      return;
    }
    const pending = this.runtimeAckPending.get(pendingId);
    if (!pending) {
      return;
    }
    if (event.event === 'runtime.accepted') {
      pending.resolve(event.payload);
      return;
    }
    const message =
      typeof event.payload.error === 'string' ? event.payload.error : i18n.t('network.requestFailed');
    const code = typeof event.payload.code === 'string' ? event.payload.code : undefined;
    const error = this.createWebError(message, code, pendingId, true);
    error.payload = event.payload;
    pending.reject(error);
  }

  private rejectRuntimeAckPending(requestId: string, reason: unknown): void {
    const pending = this.runtimeAckPending.get(requestId);
    if (!pending) {
      return;
    }
    pending.reject(reason);
  }

  private rejectAllRuntimeAckPending(reason: unknown): void {
    const ids = [...this.runtimeAckPending.keys()];
    for (const id of ids) {
      this.rejectRuntimeAckPending(id, reason);
    }
  }

  private abortInflight(): void {
    this.inflight.forEach((controller) => {
      controller.abort();
    });
    this.inflight.clear();
    this.sseInflight.clear();
    this.sseSuperseded.clear();
    this.pendingInterrupts.clear();
  }

  // Team results arrive on the live subscription, not necessarily on the approval POST.
  // Release only the completed call's reader. Other members may still be waiting.
  private releaseTeamApprovalReader(sessionId: string, event: WsEvent): void {
    if (event.event !== 'chat.tool_result' || event.payload.session_id !== sessionId) return;
    const teamApprovalCallId = pickHeaderString(event.payload.tool_call_id);
    if (!teamApprovalCallId) return;
    const interrupt = pickHeaderString(event.payload.interrupt_id);
    const owner = pickHeaderString(event.payload.member_name) || pickHeaderString(event.payload.role);
    // Different members may use the same tool call id. Never guess on an ambiguous result.
    const matches = [...this.sseInflight].filter(([, entry]) =>
      entry.sessionId === sessionId && entry.teamApprovalCallId === teamApprovalCallId
      && (!interrupt || entry.teamInterruptId === interrupt)
      && (!owner || !entry.teamApprovalOwner || entry.teamApprovalOwner === owner));
    if (matches.length === 1) this.abortSseInflight({ sessionId, onlyRequestId: matches[0][0] });
  }

  private abortSseInflight(opts: {
    exceptRequestId?: string; sessionId?: string; permissionId?: string; onlyRequestId?: string;
  } = {}): void {
    const { exceptRequestId, sessionId, permissionId, onlyRequestId } = opts;
    if (!sessionId) {
      return;
    }
    const toAbort: string[] = [];
    this.sseInflight.forEach((entry, id) => {
      if (id === exceptRequestId || entry.sessionId !== sessionId
        || (permissionId && entry.permissionId !== permissionId)
        || (onlyRequestId && id !== onlyRequestId)) {
        return;
      }
      toAbort.push(id);
    });
    for (const id of toAbort) {
      const entry = this.sseInflight.get(id);
      this.sseInflight.delete(id);
      this.sseSuperseded.add(id);
      entry?.controller.abort();
    }
  }

  /**
   * 企业版后台会话的回复流超过上限时，让最早接收的那几条让出浏览器连接。
   * 走 sseSuperseded 收尾：不发 interrupt，也不算发送失败，团队仍在后台运行。
   */
  private yieldBackgroundReplyStreams(sendingSessionId?: string): void {
    if (!isEnterprise()) return;
    const keepSessionIds = new Set([sendingSessionId ?? '', this.foregroundSessionId]);
    for (const requestId of selectReplyStreamsToYield(this.sseInflight, keepSessionIds, MAX_BACKGROUND_REPLY_STREAMS)) {
      const entry = this.sseInflight.get(requestId);
      this.sseInflight.delete(requestId);
      this.sseSuperseded.add(requestId);
      entry?.controller.abort();
    }
  }

  private updateState(state: WebConnectionState): void {
    if (state === 'closed' || state === 'reconnecting') clearRequestParams();
    this.state = state;
    this.stateHandlers.forEach((handler) => {
      handler(state);
    });
  }

  private generateRequestId(): string {
    return this.nextRequestId();
  }

  private createWebError(
    message: string,
    code?: string,
    requestId?: string,
    retriable = false
  ): WebError {
    const error = new Error(message) as WebError;
    error.code = code;
    error.requestId = requestId;
    error.retriable = retriable;
    return error;
  }

  private isRetriableCode(code?: string): boolean {
    return (
      code === 'REQUEST_TIMEOUT' ||
      code === 'WS_DISCONNECTED' ||
      code === 'WS_NOT_READY' ||
      code === 'HTTP_ERROR' ||
      code === 'SERVICE_UNAVAILABLE'
    );
  }

  private asWebError(error: unknown, requestId?: string, retriable = false): WebError {
    if (error instanceof Error && 'code' in error) {
      return error as WebError;
    }
    const message = error instanceof Error ? error.message : i18n.t('network.requestFailed');
    return this.createWebError(message, 'HTTP_ERROR', requestId, retriable);
  }
}
