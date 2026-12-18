import { federatedTokenForRequest } from '../auth/manager/authSession';
import { resolveUserId } from '../utils/userId';

export interface RuntimeScope {
  userId?: string;
  groupId?: string;
  botId?: string;
  /** "{runtime_template_id}_{agent_template_id}" */
  agentId?: string;
  runtimeTemplateId?: string;
  /** Agent 配置模板 id：本次上传门禁只需要该字段 */
  agentTemplateId?: string;
  /** 透传扩展字段，键为 REQUEST_EXT_FIELDS 中的 name；仅保存在内存。 */
  ext: Record<string, string>;
}

/**
 * HTTP 透传扩展字段注册表：前端唯一需要维护的透传字段清单。出厂为空：
 * 透传字段属于部署契约，由接入方按需启用（方式见下方示例）。
 *
 * - ``name`` 是后端 JIUWENSWARM_REQUEST_EXT_FORWARD_HEADERS 白名单中的原始字段名，
 *   同时作为入站 URL query 键与出站 HTTP header 名（网关按大小写不敏感匹配）。
 * - ``queryAliases``（可选）：整页跳转后恢复上下文时额外兼容的 URL query
 *   别名，仅当宿主 URL 参数名与 ``name`` 不一致时才需要；不写则只按
 *   ``name`` 解析。
 * - 新增透传字段：在此追加一项，并同步服务端白名单环境变量即可；
 *   解析、WS 握手 query、HTTP header、入口 URL 恢复全部自动生效。
 *
 * 示例——新增机构号字段 ``orgCode``（宿主在入口 URL 注入 ``?orgCode=001``）：
 * 1. 本数组追加一行 ``{ name: 'orgCode' }``；宿主 URL 用别名传递时写
 *    ``{ name: 'orgCode', queryAliases: ['orgNo'] }``。
 * 2. 服务端白名单追加：``JIUWENSWARM_REQUEST_EXT_FORWARD_HEADERS=...,orgCode``。
 * 之后 Agent 侧经 ``get_ext()`` 读取；值含中文等非 ASCII 字符时出站 header
 * 自动 ``encodeURIComponent`` 编码。
 *
 * 注意：字段名应避免下划线——默认配置的 nginx 会丢弃带下划线的请求头
 * （如需下划线名，须在代理链各层 nginx 开 ``underscores_in_headers on``）。
 */
export interface RequestExtField {
  name: string;
  queryAliases?: string[];
}

export const REQUEST_EXT_FIELDS: RequestExtField[] = [];

/** Authorization 有本地 token 兜底且不做百分号编码，在通用透传循环中单独处理。 */
const AUTH_FIELD = 'Authorization';

function pickString(value: unknown): string | undefined {
  if (typeof value !== 'string') {
    return undefined;
  }
  const normalized = value.trim();
  return normalized || undefined;
}

function pickQueryAlias(query: URLSearchParams, ...keys: string[]): string | undefined {
  for (const key of keys) {
    const value = query.get(key)?.trim();
    if (value) return value;
  }
  return undefined;
}

/** 控制字符（含 CR/LF、DEL）：浏览器 fetch/XHR 的非法 header 值。 */
function hasControlChars(value: string): boolean {
  return /[\u0000-\u001f\u007f]/.test(value);
}

function encodeHttpHeaderValue(value: string): string {
  // 控制字符（含 CR/LF，码点 ≤255 会被 isByteString 判真）在浏览器
  // fetch/XHR 中属非法 header 值，必须与 >255 一并编码。
  return isByteString(value) && !hasControlChars(value)
    ? value
    : encodeURIComponent(value);
}

/** 按 REQUEST_EXT_FIELDS 过滤并归一化扩展字段（未知键丢弃，值 trim）。 */
function pickExt(ext: Record<string, string> | undefined): Record<string, string> {
  const out: Record<string, string> = {};
  if (!ext) return out;
  for (const field of REQUEST_EXT_FIELDS) {
    const value = pickString(ext[field.name]);
    if (value) out[field.name] = value;
  }
  return out;
}

/** 导出注册表顺序的 [字段名, 值] 列表，供入口 URL 恢复等场景复用。 */
export function requestExtEntries(
  scope: RuntimeScope | undefined,
): Array<[string, string]> {
  const entries: Array<[string, string]> = [];
  if (!scope?.ext) return entries;
  for (const field of REQUEST_EXT_FIELDS) {
    // Authorization 只走 header 通道：进 WS 握手 query / 入口 URL 会把凭据
    // 留在浏览器历史、Referer 与网关访问日志（与 buildRuntimeIdentityHeaders
    // 的特例保持一致）。
    if (field.name === AUTH_FIELD) continue;
    const value = scope.ext[field.name];
    if (value) entries.push([field.name, value]);
  }
  return entries;
}

/**
 * 从嵌入页 URL 解析 runtime 路由身份（group/bot/user）、Agent 模板 id 与平台展示身份。
 * 个人版可仅有 user_id；企业版由宿主注入完整三元组。
 * 展示身份用 ``agent_identity_id`` 作为 query 键，避免与既有的 ``agent_id``
 * 路由参数（模式内 Agent id）冲突。
 */
export function parseRuntimeScope(search: string): RuntimeScope {
  const query = new URLSearchParams(search);
  const ext: Record<string, string> = {};
  for (const field of REQUEST_EXT_FIELDS) {
    const value = pickQueryAlias(query, field.name, ...(field.queryAliases ?? []));
    if (value) ext[field.name] = value;
  }
  return {
    userId: pickQueryAlias(query, 'user_id', 'X-User-Id'),
    groupId: pickQueryAlias(query, 'group_id', 'X-Group-Id'),
    botId: pickQueryAlias(query, 'bot_id', 'X-Bot-Id'),
    agentId: pickQueryAlias(query, 'agent_identity_id', 'X-Agent-Identity-Id'),
    runtimeTemplateId: pickQueryAlias(query, 'runtime_template_id', 'X-Runtime-Template-Id'),
    agentTemplateId: pickQueryAlias(query, 'agent_template_id', 'X-Agent-Template-Id'),
    ext,
  };
}

let runtimeScope: RuntimeScope =
  typeof window === 'undefined' ? { ext: {} } : parseRuntimeScope(window.location.search);

export function setRuntimeScope(scope: RuntimeScope): void {
  runtimeScope = {
    userId: scope.userId?.trim() || undefined,
    groupId: scope.groupId?.trim() || undefined,
    botId: scope.botId?.trim() || undefined,
    agentId: scope.agentId?.trim() || undefined,
    runtimeTemplateId: scope.runtimeTemplateId?.trim() || undefined,
    agentTemplateId: scope.agentTemplateId?.trim() || undefined,
    ext: pickExt(scope.ext),
  };
}

export function getRuntimeScope(): RuntimeScope {
  if (typeof window === 'undefined') {
    return runtimeScope;
  }
  const current = parseRuntimeScope(window.location.search);
  runtimeScope = {
    userId: current.userId ?? runtimeScope.userId,
    groupId: current.groupId ?? runtimeScope.groupId,
    botId: current.botId ?? runtimeScope.botId,
    agentId: current.agentId ?? runtimeScope.agentId,
    runtimeTemplateId: current.runtimeTemplateId ?? runtimeScope.runtimeTemplateId,
    agentTemplateId: current.agentTemplateId ?? runtimeScope.agentTemplateId,
    // URL query 只用于嵌入入口在整页跳转后恢复透传上下文；
    // 同名键以 URL 值优先（与 dev-stable 源版合并方向一致），内存值兜底。
    ext: { ...runtimeScope.ext, ...current.ext },
  };
  // 个人版兼容：URL/内存均无 user_id 时回落 localStorage
  if (!runtimeScope.userId) {
    const fallback = pickString(resolveUserId());
    if (fallback) runtimeScope = { ...runtimeScope, userId: fallback };
  }
  return runtimeScope;
}

function isByteString(value: string): boolean {
  for (let index = 0; index < value.length; index += 1) {
    if (value.charCodeAt(index) > 255) return false;
  }
  return true;
}

/** HTTP 请求头里的路由身份。业务参数仍留在 body / query。 */
export function buildRuntimeIdentityHeaders(
  requestId: string,
  params: Record<string, unknown>,
  scope: RuntimeScope = getRuntimeScope(),
  includeFederationToken = true,
): Record<string, string> {
  const headers: Record<string, string> = { 'X-Request-Id': requestId };
  const userId = scope.userId ?? pickString(params.user_id);
  const groupId = scope.groupId ?? pickString(params.group_id);
  const botId = scope.botId ?? pickString(params.bot_id);
  const agentId = scope.agentId;
  const runtimeTemplateId = scope.runtimeTemplateId;
  const agentTemplateId = scope.agentTemplateId;
  const sessionId = pickString(params.session_id);
  const token = typeof localStorage === 'undefined'
    ? ''
    : (localStorage.getItem('openjiuwen_access_token')?.trim() ?? '');
  if (userId && isByteString(userId)) headers['X-User-Id'] = userId;
  if (groupId && isByteString(groupId)) headers['X-Group-Id'] = groupId;
  if (botId && isByteString(botId)) headers['X-Bot-Id'] = botId;
  if (agentId && isByteString(agentId)) headers['X-Agent-Identity-Id'] = agentId;
  if (runtimeTemplateId && isByteString(runtimeTemplateId)) headers['X-Runtime-Template-Id'] = runtimeTemplateId;
  if (agentTemplateId && isByteString(agentTemplateId)) headers['X-Agent-Template-Id'] = agentTemplateId;
  if (token && isByteString(token)) headers.Authorization = `Bearer ${token}`;
  const userToken = includeFederationToken && userId ? federatedTokenForRequest(userId) : null;
  if (userToken && isByteString(userToken)) headers['X-User-Token'] = `Bearer ${userToken}`;
  if (sessionId && isByteString(sessionId)) headers['X-Session-Id'] = sessionId;
  // 注册表内的透传字段按原始名出站（ASCII 直发，非 ASCII 自动百分号编码）；
  // Authorization 走上方本地 token 兜底，宿主经 ext.Authorization 覆盖时优先用宿主值。
  // Authorization 不做百分号编码（服务端期望原始 token），但控制字符（CR/LF 可经
  // 入口 URL 解码存活到 ext）一律拒发，防止请求级失败或头注入。
  const authorization = scope.ext?.[AUTH_FIELD] ?? (token ? `Bearer ${token}` : undefined);
  if (
    authorization &&
    isByteString(authorization) &&
    !hasControlChars(authorization)
  ) {
    headers[AUTH_FIELD] = authorization;
  }
  for (const field of REQUEST_EXT_FIELDS) {
    if (field.name === AUTH_FIELD) continue;
    const value = scope.ext?.[field.name] ?? pickString(params[field.name]);
    if (value) headers[field.name] = encodeHttpHeaderValue(value);
  }
  return headers;
}

/** 把当前 runtime scope 写入 WebSocket 握手 query（最小三元组 + Agent 模板 id + 展示身份下发）。 */
export function appendRuntimeScopeQuery(
  query: URLSearchParams,
  scope: RuntimeScope = getRuntimeScope(),
): URLSearchParams {
  if (scope.userId) query.set('user_id', scope.userId);
  if (scope.groupId) query.set('group_id', scope.groupId);
  if (scope.botId) query.set('bot_id', scope.botId);
  // agent_id 已被路由层的「模式内 Agent id」占用，展示身份改用 agent_identity_id。
  if (scope.agentId) query.set('agent_identity_id', scope.agentId);
  if (scope.runtimeTemplateId) query.set('runtime_template_id', scope.runtimeTemplateId);
  if (scope.agentTemplateId) query.set('agent_template_id', scope.agentTemplateId);
  for (const [name, value] of requestExtEntries(scope)) {
    query.set(name, value);
  }
  return query;
}
