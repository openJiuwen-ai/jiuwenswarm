import { scheduleCatalogRefresh, catalogScope, withCatalogCache, type CatalogItems } from '../features/catalogCache';
import {
  equipmentListFilter,
  isMcpMineFilter,
  type McpListFilter,
} from '../features/equipmentMarketplace';
import type { CatalogListParams } from '../features/equipmentListParams';
import { replaceCatalogPage } from '../features/equipmentListParams';
import { create } from 'zustand';
import { isEnterprise } from '../edition';
import i18n from '../i18n';
import { connectorApi } from '../services/connectorApi';
import type {
  ConnectorConnectResponse,
  ConnectorDetail,
  ConnectorInstallResponse,
  ConnectorSummary,
  ConnectorUninstallResult,
  McpBusyKind,
} from '../types/connector';
import type { WebError } from '../types/websocket';

export const CONNECTOR_ERROR_TOAST_ID = 'connector-market-action-error';

// 命名/组织风格照抄 cronStore.ts：inline action、无独立 actions 对象。
// connect/disconnect/registerCustom 悲观更新——这几个是重操作，且有 busyMap/
// 占位卡遮盖"进行中"，等后端返回真实态再 set 更稳妥。catch 静默降级（清空/复位，不抛出）。
//
// 2026-08-15 去除全局启用/禁用（状态C）：enabledMap/enable/disable 整个删除，MCP 不再有这个
// 维度，见 state-model-rectification-v2-remove-global-toggle.md。原来 enable/disable 那套
// "乐观更新+失败回滚"模式不再需要了。
//
// 2026-08-10 按新 MCP 接口文档整体改造，两处关键简化：
// 1. 不再有 myConnectorNames 这份 localStorage 名单。旧版用它模拟"曾经连接过的 MCP"来判断
//    "我的MCP"归属，是因为旧接口没有 source 字段。（2026-08-17 更新：这条结论对 built_in 不再
//    完全成立，见下方"广场/我的两份列表"说明——但 customize 恒在"我的"这半依然对。）
// 2. enabledMap 不再是纯前端乐观维护：loadList/loadDetail 现在直接用后端下发的真实 enabled 字段
//    做种子，页面刷新后不会再把"其实是禁用"的 MCP 误显示成"已启用"（旧版的兜底 `?? true` 只在
//    没连接过 enable/disable 时生效，是真实 bug，不是无害简化）。
// 3. detail/tools 合并成一个 cache——mcp.show 现在一次性带回 skills+tools，不再要单独的
//    connector.list_tools 请求；且按文档 §5.2.1 缓存策略，connect/disconnect/enable/disable/
//    registerCustom 成功后要清掉对应 name 的 detail 缓存（旧版完全没有这层失效逻辑）。
//
// 2026-08-10 状态机重构：
// - busyName（单值，全代码库 0 处读取）改成 busyMap（per-name Record，和 enabledMap 对称）。
//   connect/disconnect/deleteConnector/saveCredentialsAndConnect 操作前置 busyMap[name]=true、
//   完成/失败清 false，让 mcpState.ts 的 deriveCardState 能基于 busy 判断"连接中"占位，统一了
//   旧版"connect 走 busyName、registerCustom 走 connectionState='connecting'"两条不一致路径。
// - connect 动作发请求前补 patchConnection(name,'connecting') + busyMap[name]=true，让卡片层
//   基于 connectionState 也能看到"连接中"，不再只靠 busy。
// - registerCustom 占位卡删除 connected: false（字段已从 ConnectorSummary 移除）。
// - enabledMap 在派生层（mcpState.ts deriveCardState 入参）用 `?? false` 兜底，不在 store 改。
//
// 2026-08-17 广场/我的改成后端两份列表（MCP 接口文档 v2 §5.1）：
// mcp.list 现在要求 filter 参数，'builtin' = 全部预置（含未连接），'local' = 已连接的预置 +
// 全部自定义（不含未连接的预置）。实测过 dev_aipc_feat_v2 分支：缺省 filter 时后端按 'builtin'
// 处理，之前"只调一次 mcp.list({}) 靠前端按 source 分流"的做法会让"我的MCP"完全看不到自定义
// MCP——不是理论风险，是已确认的真实 bug（评估记录见
// cjh/feature/MCP/_migration/mcp-interface-v2-gap-assessment.md）。用户已确认（2026-08-17）
// 按新文档实现，2026-08-10"我的 vs 广场只看 source"的结论作废——一个已连接的预置 MCP 现在
// 应该同时出现在"广场"和"我的MCP"里，不再是"customize 永远在我的、built_in 永远在广场"这种
// 与连接状态无关的静态归属。
//
// 三份列表的关系：
// - builtinConnectors：filter='builtin' 的原始结果，"MCP广场"tab 直接渲染这个。
// - myConnectors：filter='local' 的原始结果，"我的MCP"tab 直接渲染这个。广场分页/搜索会改写这份数组。
// - mineConnectorsFull：未筛选、完整的「我的」列表快照，只给企业版会话 prune 用。广场分页/搜索
//   不得覆盖它，避免把当前页或搜索结果误当成用户全部可用连接器。
// - connectors：按 name 合并两次 fetch 的并集视图（后 fetch 的覆盖前 fetch 的同名项），供
//   "不关心当前在哪个tab、只要按 name 查/枚举全部已知 MCP"的场景使用——McpDetailPage 的详情
//   查找（用户可能从任一 tab 点进来）、InputArea 会话内 MCP 选择器（要看全部已连接 MCP，不分
//   来源）、CreatePluginPage 绑定 MCP 的选择器（要能选到广场+我的的全部条目）。
export type ConnectorListBucket = 'catalog' | 'mine';

export interface ConnectorListMeta {
  total: number;
  page: number;
  pageSize: number;
  hasMore: boolean;
  degraded: boolean;
  truncated: boolean;
  categories: Array<{ category: string; count: number }>;
}

export const EMPTY_CONNECTOR_LIST_META: ConnectorListMeta = {
  total: 0,
  page: 1,
  pageSize: 20,
  hasMore: false,
  degraded: false,
  truncated: false,
  categories: [],
};

export interface ConnectorListOptions {
  silent?: boolean;
  refresh?: boolean;
  sourceId?: string;
  /** Full list query; omitted reuses the last query for the same bucket (polling). */
  params?: CatalogListParams;
  /** Reuse the last query for this bucket; only market-owned refreshes set this. */
  reuseParams?: boolean;
  /** Append the next server page instead of replacing the bucket. */
  append?: boolean;
}

function listBucket(filter: McpListFilter): ConnectorListBucket {
  return isMcpMineFilter(filter) ? 'mine' : 'catalog';
}

function hasMineListFilter(params: CatalogListParams): boolean {
  if (typeof params.query === 'string' && params.query.trim()) return true;
  if (typeof params.category === 'string' && params.category.trim() && params.category !== 'all') {
    return true;
  }
  if (params.installed !== undefined) return true;
  if (params.source === undefined) return false;
  const sources = (Array.isArray(params.source) ? params.source : [params.source])
    .map((value) => String(value || '').trim())
    .filter(Boolean);
  return sources.length > 0;
}

function isAuthoritativeMineList(
  requestParams: CatalogListParams,
  meta: ConnectorListMeta,
  append: boolean,
): boolean {
  if (append) return false;
  if (typeof requestParams.page === 'number' && requestParams.page > 1) return false;
  if (hasMineListFilter(requestParams)) return false;
  return meta.hasMore !== true;
}

function metaFromResponse(response: CatalogItems<ConnectorSummary>): ConnectorListMeta {
  const page = response as unknown as Partial<ConnectorListMeta>;
  return {
    total: typeof page.total === 'number' ? page.total : response.length,
    page: typeof page.page === 'number' ? page.page : 1,
    pageSize: typeof page.pageSize === 'number' ? page.pageSize : response.length,
    hasMore: page.hasMore === true,
    degraded: page.degraded === true,
    truncated: page.truncated === true,
    categories: Array.isArray(page.categories) ? page.categories : [],
  };
}

function metaSignature(meta: ConnectorListMeta): string {
  return [
    meta.total,
    meta.page,
    meta.pageSize,
    meta.hasMore ? '1' : '0',
    meta.degraded ? '1' : '0',
    meta.truncated ? '1' : '0',
    meta.categories.map((entry) => `${entry.category}:${entry.count}`).join(','),
  ].join('|');
}

function mergeCatalogPages(existing: ConnectorSummary[], fresh: ConnectorSummary[]): ConnectorSummary[] {
  const seen = new Set<string>();
  const merged: ConnectorSummary[] = [];
  for (const item of [...existing, ...fresh]) {
    const key = item.id || item.runtimePackageName;
    if (seen.has(key)) continue;
    seen.add(key);
    merged.push(item);
  }
  return merged;
}

export interface ConnectorBatchResult {
  id: string;
  ok: boolean;
  skipped?: boolean;
  code?: string;
  error?: string;
}

interface ConnectorState {
  builtinConnectors: ConnectorSummary[];
  myConnectors: ConnectorSummary[];
  connectors: ConnectorSummary[];
  /** Unfiltered complete mine/local list used by enterprise session prune. */
  mineConnectorsFull: ConnectorSummary[];
  /** True after a successful full unfiltered mine/local list response, including an empty list. */
  mineListLoaded: boolean;
  detailCache: Record<string, ConnectorDetail>;
  isLoading: boolean;
  error: string | null;
  /** Enterprise catalogue list failed; kept after toast clears so the plaza can show retry. */
  catalogListFailed: boolean;
  /** 最近一次 connect/installPackage 失败的原始 wire 错误码；供消费方按 installOutcome 策略判定结果是否未知。 */
  errorCode: string | null;
  // 成功操作后的反馈文案（连接成功/删除成功等），顶层 index.tsx 订阅它弹绿色 Toast，
  // 和 error 对称——之前只有 error 没有 success，导致注册成功只能靠 UI 跳转暗示，没有明确提示。
  successMessage: string | null;
  noticeMessage: string | null;
  // per-name 重操作进行中标记，取值是具体操作种类（connect/disconnect/saveCredentialsAndConnect
  // 之一），不忙就是 undefined。操作前置具体种类、完成/失败清
  // undefined。mcpState.ts deriveCardState 据此判断"连接中"占位，优先于 connectionState——
  // 操作进行中即使后端态还没翻也显示占位，遮盖瞬时不一致。
  // 旧版是单值 busyName: string | null，但全代码库 0 处读取；改成 per-name map 后和 enabledMap
  // 对称，且允许同一时刻多个 MCP 处于不同操作阶段（用户切卡片查看不互相干扰）。
  // 2026-08-11：又从 boolean 改成具体操作种类——纯 boolean 只能让卡片统一显示"连接中"，点
  // "解绑"（disconnect 也置 busy）时同样显示"连接中"会误导用户，见 mcpState.ts busyLabelKey。
  // 2026-08-17：'delete' 取值随 deleteConnector action 一并删除，不再有"删除中"这个分支。
  busyMap: Record<string, McpBusyKind | undefined>;
  /** Last catalogue source_id used for filter=hub/builtin (enterprise multi-source). */
  catalogSourceId: string | null;
  /** Server paging/facet metadata per list bucket. */
  listMeta: Record<ConnectorListBucket, ConnectorListMeta>;
  /** Last query per bucket; silent polling reuses it so pagination is preserved. */
  listParams: Record<ConnectorListBucket, CatalogListParams>;

  loadList: (
    filter: McpListFilter,
    options?: ConnectorListOptions,
  ) => Promise<boolean>;
  /** Unpaged unfiltered mine/local list; used before enterprise new-session send. */
  ensureFullMineList: () => Promise<boolean>;
  loadDetail: (
    name: string,
    options?: { refresh?: boolean; sourceId?: string; id?: string; source?: string },
  ) => Promise<void>;
  /** Merge catalogue/search hits into the lookup view used by detail pages. */
  rememberConnectors: (items: ConnectorSummary[]) => void;
  installPackage: (
    assetId: string,
    options?: { sourceId?: string; versionId?: string; packageName?: string },
  ) => Promise<ConnectorInstallResponse | null>;
  uninstallPackage: (
    identifier: string,
    options?: { sourceId?: string },
  ) => Promise<boolean>;
  /** Batch uninstall; returns per-item results from the server. */
  uninstallPackages: (
    ids: string[],
    options?: { sourceId?: string },
  ) => Promise<ConnectorUninstallResult[]>;
  connect: (name: string, options?: { silentSuccess?: boolean }) => Promise<ConnectorConnectResponse | null>;
  disconnect: (name: string) => Promise<void>;
  /** Batch enable: connect each name sequentially, skipping already-connected ones. */
  connectMany: (names: string[]) => Promise<ConnectorBatchResult[]>;
  /** Batch disable: disconnect each name sequentially, skipping already-disconnected ones. */
  disconnectMany: (names: string[]) => Promise<ConnectorBatchResult[]>;
  // 2026-08-17：deleteConnector（mcp.delete_custom，彻底删除自定义 MCP）的 UI 入口一度在
  // McpDetailPage 整体移除，这个 action 当时随之删除。2026-08-19 用户明确要求恢复：详情页断联态
  // （customize 且未连接）的"卸载"按钮要走真删除，不能只是再调一次 disconnect——那样"卸载"这个
  // 文案名不副实，实际效果还是解绑。成功后从三份列表里彻底移除该条目（不像 disconnect 那样只是
  // patch 状态字段），调用方拿到 false 表示失败，据此决定要不要继续停留在详情页。
  deleteConnector: (name: string) => Promise<boolean>;
  // 取代旧版 authComplete：一次 hold-open 请求等到最终结果，调用方（CliAuthModal）不用再自己轮询。
  waitAuth: (name: string, stepIndex: number) => Promise<ConnectorConnectResponse | null>;
  startOAuth: (name: string) => Promise<ConnectorConnectResponse | null>;
  cancelConnectAction: (name: string) => Promise<void>;
  // 插"连接中"占位卡片（同步，调用方不 await 也能立刻看到）→ 长 RPC（mcp.register_custom
  // 内部"写配置→探活→注册"，hold 住到探活完成，最长 10min，见 MCP 接口文档 §5.6）在后台跑
  // →跑完 patchConnection 更新占位卡片态 + loadList 拉真实数据覆盖。成功弹 success Toast、
  // 失败弹 error Toast（带真实后端错误）。
  // 2026-08-11 从纯 fire-and-forget（返回 void）改成返回 Promise：原来的设计是"调完立即让 UI
  // 跳我的MCP，用户在那边看占位卡从连接中变已连接"，但用户实测发现 ConnectorMarket/index.tsx
  // 一旦切回 market 视图会立刻非静默 loadList 一次，这次 loadList 跑在 register_custom 的 10min
  // 长 RPC 真正落地之前，会用后端"还没这条记录"的真实态整份覆盖掉刚插的占位卡，导致用户跳过去
  // 那一刻列表里根本看不到刚创建的 MCP。改成返回 Promise 后，唯一调用方（RegisterMcpPage.tsx）
  // 可以自己选择 await 到真正结果出来再跳转，不再依赖"占位卡活得比这次 loadList 久"这个不成立
  // 的时序假设；调用方也可以选择不 await（该方法本身依然是"先同步插占位卡"，语义不变）。
  registerCustom: (params: {
    name: string;
    transport: 'stdio' | 'sse' | 'http' | 'streamable-http';
    command?: string;
    args?: string[];
    env?: Record<string, string>;
    url?: string;
    headers?: Record<string, string>;
    timeoutS?: number | null;
    dynamicTokenUrl?: string | null;
    sslVerify?: boolean | null;
    serverTlsVerify?: boolean | null;
  }, options?: { isEdit?: boolean }) => Promise<ConnectorConnectResponse | null>;
  saveCredentialsAndConnect: (name: string, tokens: Record<string, string>) => Promise<ConnectorConnectResponse | null>;
  clearError: () => void;
  clearSuccess: () => void;
  clearNotice: () => void;
}

function patchConnection(
  connectors: ConnectorSummary[],
  name: string,
  connectionState: ConnectorSummary['connectionState'],
): ConnectorSummary[] {
  return connectors.map((c) => (c.name === name ? { ...c, connectionState } : c));
}

// 2026-08-17：广场/我的拆成两份原始列表后，任何按 name 的重操作（connect/disconnect/
// registerCustom）都可能命中 builtinConnectors/myConnectors/connectors 三份数组里的任意子集
// （比如一个刚连上的预置 MCP 在 builtinConnectors 里有、myConnectors 里还没有——要等下面的
// scheduleQuickRefresh 重新拉 local 才会补进去，见该函数注释）。这个 helper 统一对三份数组
// 做同样的 map，调用点不用分别写三遍。
// 2026-08-17 同日追加：原来还有一个对称的 removeFromAll（filter 掉某 name），当时只被已删除的
// deleteConnector action 用，随它一起删掉过；2026-08-19 deleteConnector 恢复后不再单独拆出这个
// helper——只有一个调用点，直接在 deleteConnector 里内联 filter，没必要为了对称性重新抽象。
function patchConnectionAll(
  state: Pick<ConnectorState, 'connectors' | 'builtinConnectors' | 'myConnectors' | 'mineConnectorsFull'>,
  name: string,
  connectionState: ConnectorSummary['connectionState'],
): Pick<ConnectorState, 'connectors' | 'builtinConnectors' | 'myConnectors' | 'mineConnectorsFull'> {
  return {
    connectors: patchConnection(state.connectors, name, connectionState),
    builtinConnectors: patchConnection(state.builtinConnectors, name, connectionState),
    myConnectors: patchConnection(state.myConnectors, name, connectionState),
    mineConnectorsFull: patchConnection(state.mineConnectorsFull, name, connectionState),
  };
}

// connectors（合并视图）的更新方式：按 name 用最新一次 fetch 的结果覆盖旧值，不在两次 fetch
// 之间的项保留原样——builtin/local 两份原始结果各自持有权威数据，合并视图只是把它们按 name
// 拍平方便按名查找，不代表"这个 name 一定同时在两份原始列表里都出现过"。
function mergeByName(existing: ConnectorSummary[], fresh: ConnectorSummary[]): ConnectorSummary[] {
  const map = new Map(existing.map((c): [string, ConnectorSummary] => [c.name, c]));
  for (const item of fresh) map.set(item.name, item);
  return Array.from(map.values());
}

// #8380：列表刷新时保留本地连接失败态（修 #8356 验证时发现的独立缺陷）。connect 失败后前端把卡片置 error（红点+「重试」），
// 但后端 rollback_failed_connect 会把记录回滚成 registered，任何列表快照里它都只是
// disconnected——直接整表替换会在失败后的一瞬间把错误态冲回「未连接」，重试按钮变回连接，
// 失败反馈消失。刷新源很多且都正当（scheduleQuickRefresh、切 tab、webClient 重连、目录缓存
// 后台轮询、扩展面板打开、注册/导入后回拉），逐个去堵是打地鼠，这里在写回口统一保护。
// 规则是单向的：仅当本地为 error 且新快照仍为 disconnected 时保留 error；快照为
// connecting/connected（真实状态推进）或本地没有该项时跟随快照。用户对该连接器的再操作
// （重连/编辑/删除/启停）都走 action 直接写状态，不经过这里，失败态随之自然清除。
// install() 早有"失败态保持到用户再次操作"的约定（失败后跳过自身回拉），本函数把那层
// 保护扩展到所有外部刷新源。
// 注意：列表数组对象上还挂着目录缓存元数据（.cache，见 CatalogItems），静默轮询的
// "内容没变就保留原数组"判断依赖它做签名比较——map 替换时必须原样带上，否则 error
// 卡片在场期间每轮轮询都会误判"缓存变了"而整表重写。
function preserveFailureState(
  previous: ConnectorSummary[],
  fresh: CatalogItems<ConnectorSummary>,
): CatalogItems<ConnectorSummary> {
  const failedNames = new Set(
    previous.filter((c) => c.connectionState === 'error').map((c) => c.name),
  );
  if (failedNames.size === 0) return fresh;
  return withCatalogCache(
    fresh.map((c) =>
      failedNames.has(c.name) && c.connectionState === 'disconnected'
        ? { ...c, connectionState: 'error' as const }
        : c,
    ),
    fresh.cache,
  );
}

// Enterprise catalogue show is scoped by source_id; same package name from two
// sources must not share one cache slot. Personal / customize omit sourceId → bare name.
export function detailCacheKey(
  name: string,
  sourceId?: string | null,
  source?: string | null,
): string {
  const id = String(name || '').trim();
  const src = (typeof sourceId === 'string' ? sourceId : '').trim();
  const kind = isEnterprise() && typeof source === 'string' ? source.trim() : '';
  const base = src ? `${src}:${id}` : id;
  return kind ? `${base}:${kind}` : base;
}

// connect/disconnect/enable/disable/registerCustom 成功后，name 对应的 detail 缓存（含 tools）
// 必须失效——见文档 §5.2.1，这几个操作都可能改变已连接态/enabled/tools 可见性。
// Drop every source-scoped variant (`name` and `*:name`) — callers often only know runtime name.
function invalidateDetail(detailCache: Record<string, ConnectorDetail>, name: string): Record<string, ConnectorDetail> {
  const wanted = String(name || '').trim();
  if (!wanted) return detailCache;
  const suffix = `:${wanted}`;
  let changed = false;
  const next = { ...detailCache };
  for (const key of Object.keys(next)) {
    if (
      key === wanted
      || key.endsWith(suffix)
      || (isEnterprise() && (key.startsWith(`${wanted}:`) || key.includes(`:${wanted}:`)))
    ) {
      delete next[key];
      changed = true;
    }
  }
  return changed ? next : detailCache;
}

// 2026-08-20 MCP 连接错误提示友好化：CLI 型 MCP 失败时后端下发
// code（MCP_RUNTIME_MISSING 等四种）+ runtime + install_cmd；这里按 code
// 映射 i18n 文案，其余错误回退 error.message。
// mcp.install 内联的 connect_failed 复用同一套映射。
const RUNTIME_LABELS: Record<string, string> = { node: 'Node.js', python: 'Python' };

interface McpFailureFields {
  code?: string;
  runtime?: string;
  installCmd?: string;
  command?: string;
  status?: string;
  message?: string;
  /** Connector name in scope at the failing call site (MCP_NOT_FOUND copy). */
  name?: string;
}

function friendlyMcpFailure(fields: McpFailureFields): string {
  const runtime = fields.runtime ?? '';
  const label = (runtime && RUNTIME_LABELS[runtime]) || runtime;
  const installCmd = fields.installCmd ?? '';

  if (fields.code === 'MCP_RUNTIME_MISSING') {
    return label
      ? i18n.t('connectorMarket.errors.runtimeMissingNamed', { runtime: label })
      : i18n.t('connectorMarket.errors.runtimeMissing');
  }
  if (fields.code === 'MCP_INSTALL_NETWORK') return i18n.t('connectorMarket.errors.installNetwork');
  if (fields.code === 'MCP_INSTALL_SCRIPT_DEP') {
    return i18n.t('connectorMarket.errors.installScriptDep');
  }
  if (fields.code === 'MCP_CLI_INCOMPLETE') {
    return installCmd
      ? i18n.t('connectorMarket.errors.cliIncompleteNamed', { command: installCmd })
      : i18n.t('connectorMarket.errors.cliIncomplete');
  }
  // Probe/preflight failures: the backend classifies them into codes; map to
  // actionable text instead of showing its raw generic message.
  if (fields.code === 'MCP_AUTH_REJECTED') return i18n.t('connectorMarket.errors.authRejected');
  if (fields.code === 'MCP_CREDENTIALS_INVALID') return i18n.t('connectorMarket.errors.credentialsInvalid');
  if (fields.code === 'MCP_AUTH_FAILED') return i18n.t('connectorMarket.errors.authTimeout');
  if (fields.code === 'MCP_HTTP_ERROR') {
    return i18n.t('connectorMarket.errors.httpError', { status: fields.status ?? '' });
  }
  if (fields.code === 'MCP_CONNECT_TIMEOUT') return i18n.t('connectorMarket.errors.connectTimeout');
  if (fields.code === 'MCP_UNREACHABLE') return i18n.t('connectorMarket.errors.unreachable');
  if (fields.code === 'MCP_COMMAND_NOT_FOUND') {
    return i18n.t('connectorMarket.errors.commandNotFound', { command: fields.command ?? '' });
  }
  if (fields.code === 'MCP_HANDSHAKE_FAILED') return i18n.t('connectorMarket.errors.handshakeFailed');
  if (fields.code === 'MCP_INVALID_CONFIG') return i18n.t('connectorMarket.errors.invalidConfig');
  if (fields.code === 'MCP_CONNECT_FAILED') return i18n.t('connectorMarket.errors.connectFailed');
  if (isEnterprise() && fields.code === 'MCP_NAME_CONFLICT') {
    return fields.name
      ? i18n.t('connectorMarket.errors.nameConflictNamed', { name: fields.name })
      : i18n.t('connectorMarket.errors.nameConflict');
  }
  // A connector absent from this machine (e.g. a package references one that
  // was never installed): the raw backend text is English, map to actionable copy.
  if (fields.code === 'MCP_NOT_FOUND') {
    return fields.name
      ? i18n.t('connectorMarket.errors.notFoundNamed', { name: fields.name })
      : i18n.t('connectorMarket.errors.notFound');
  }
  return fields.message ?? ''; // 兜底：非 CLI 边界失败，展示原文
}

function friendlyCliError(error: unknown, name?: string): string {
  if (!(error instanceof Error)) return String(error);
  const payload = (error as WebError).payload as
    | { runtime?: string; install_cmd?: string; command?: string; status?: string }
    | undefined;
  return friendlyMcpFailure({
    code: (error as WebError).code,
    runtime: payload?.runtime,
    installCmd: payload?.install_cmd,
    command: payload?.command,
    status: payload?.status,
    message: error.message,
    name,
  });
}

/** 取失败对象上的 wire 错误码；无码返回 null。settle 据此按 installOutcome 策略判定结果是否未知。 */
function failureCodeOf(error: unknown): string | null {
  const code = (error as WebError | undefined)?.code;
  return typeof code === 'string' && code.trim() ? code.trim() : null;
}

// 连接、断开或删除完成后补一次快速刷新，将乐观更新校准为后端真实状态。
// 用 debounce（清掉上一个定时器再重新计时）而不是每次操作都各自起一个 setTimeout，避免短时间
// 连点多个操作（比如切换好几个 MCP 的启用开关）时打出一串重复的 list 请求。
//
// 2026-08-17：同时刷 builtin 和 local 两份——mcp.list 是网关本地处理，不转发 agent、不被
// connect 这类长 RPC 阻塞（文档 §4.1），两次请求都很轻，值得都刷一遍：比如一个预置 MCP 刚连上，
// patchConnectionAll 只能更新它已经在的那几份数组，真正让它"出现在我的MCP列表里"这件事只有
// 重新拉一次 local 才做得到（patch 只改已有项的字段，不会往数组里新增项）。
let quickRefreshTimer: number | null = null;
const QUICK_REFRESH_DELAY_MS = 1500;

function catalogListFilter(): 'plaza' {
  return equipmentListFilter('mcp', 'catalog');
}

function scheduleQuickRefresh(get: () => ConnectorState): void {
  if (quickRefreshTimer !== null) window.clearTimeout(quickRefreshTimer);
  quickRefreshTimer = window.setTimeout(() => {
    quickRefreshTimer = null;
    void get().loadList(catalogListFilter(), { silent: true, reuseParams: true });
    void get().loadList('mine', { silent: true, reuseParams: true });
  }, QUICK_REFRESH_DELAY_MS);
}

// ExtensionPickerPanel 每次打开都无条件重新 loadList，
// 同一个 filter 可能有多次调用同时在途（比如上一次请求撞上网关卡顿还没回来，用户就关了面板
// 又重新打开，打出了第二次）。没有这层保护时，先发出但后落地的旧请求——不管它最终是成功还是
// 超时失败——会在它姗姗来迟的那一刻，把这期间已经由更新的请求成功写入的数据重新覆盖掉：这正是
// 用户 2026-08-18 实测复现的现象（控制台 `myConnectors` 明明有 7 条数据，面板却渲染成空）。
// 用一个按 filter 自增的序号给每次调用打标记，只有当前仍是"这个 filter 最后一次发起的调用"，
// 它的结果（无论成功失败）才允许写入 state；比它更晚发起的调用已经存在，说明这次结果已经过时，
// 直接丢弃、不覆盖任何东西——不管这次结果本身是好是坏。
const listRequestSeq: Record<ConnectorListBucket, number> = { catalog: 0, mine: 0 };

// 静默轮询仅校准：内容与 cache 元数据都没变时保留原数组，避免整表重渲染。
// cache 仍参与比较，否则刷新完成/失败时 CatalogCacheNotice 拿不到最新状态。
function connectorListSignature(items: ConnectorSummary[]): string {
  return items
    .map((item) => [
      item.id,
      item.runtimePackageName,
      item.displayName,
      item.description,
      item.category,
      item.connectionState,
      item.integrationType,
      item.hasBundledSkills ? '1' : '0',
      item.installed ? '1' : '0',
      item.source,
      item.version ?? '',
      item.icon ?? '',
      (item.tags ?? []).join(','),
    ].join('\u0001'))
    .join('\u0002');
}

function connectorCacheSignature(items: ConnectorSummary[]): string {
  return JSON.stringify((items as CatalogItems<ConnectorSummary>).cache ?? null);
}

export const useConnectorStore = create<ConnectorState>((set, get) => ({
  builtinConnectors: [],
  myConnectors: [],
  connectors: [],
  mineConnectorsFull: [],
  mineListLoaded: false,
  detailCache: {},
  isLoading: false,
  error: null,
  catalogListFailed: false,
  errorCode: null,
  successMessage: null,
  noticeMessage: null,
  busyMap: {},
  catalogSourceId: null,
  listMeta: {
    catalog: { ...EMPTY_CONNECTOR_LIST_META },
    mine: { ...EMPTY_CONNECTOR_LIST_META },
  },
  listParams: { catalog: {}, mine: {} },

  // silent=true 仅用于安装/连接后的快速校准，不改变页面的加载状态。
  loadList: async (filter, options) => {
    const silent = options?.silent ?? false;
    const append = options?.append === true;
    const bucket = listBucket(filter);
    const catalog = bucket === 'catalog';
    const explicitSourceId =
      typeof options?.sourceId === 'string' ? options.sourceId.trim() : '';
    const sourceId = catalog
      ? explicitSourceId || get().catalogSourceId || undefined
      : undefined;
    // Enterprise catalogue (hub) must send source_id; skip until a source is chosen.
    if (catalog && isEnterprise() && !sourceId) {
      if (!silent) set({ isLoading: false });
      return true;
    }
    const mySeq = ++listRequestSeq[bucket];
    const requestScope = catalogScope();
    const currentMeta = get().listMeta[bucket];
    const reuse = options?.reuseParams === true || append;
    const baseParams = options?.params
      ?? (reuse ? get().listParams[bucket] ?? {} : {});
    // Non-market consumers keep the legacy full list by omitting paging; reusing
    // an empty bucket must not silently switch it to page 1.
    const paged = options?.params !== undefined
      || append
      || (options?.reuseParams === true && Object.keys(baseParams).length > 0);
    const requestParams: CatalogListParams = {
      ...baseParams,
      filter: baseParams.filter ?? filter,
      ...(paged
        ? {
            page: append ? (currentMeta.page || 1) + 1 : (baseParams.page ?? 1),
            page_size: baseParams.page_size ?? currentMeta.pageSize ?? 20,
          }
        : {}),
    };
    if (!silent && !append) {
      set((state) => ({
        isLoading: true,
        error: null,
        ...(catalog ? { catalogListFailed: false } : {}),
        // A pending page 1 must not be raced by an append against the old window.
        listMeta: {
          ...state.listMeta,
          [bucket]: { ...EMPTY_CONNECTOR_LIST_META },
        },
      }));
    }
    try {
      const response = await connectorApi.list(requestParams, '', {
        sourceId,
        refresh: options?.refresh === true,
      });
      if (requestScope !== catalogScope()) return true;
      scheduleCatalogRefresh(
        'connectorStore.ts:' + bucket,
        response.cache,
        () => {
          void get().loadList(filter, { silent: true, sourceId, reuseParams: true });
        },
        () => listRequestSeq[bucket] === mySeq,
      );
      if (listRequestSeq[bucket] !== mySeq) return true; // 已有更新的同 bucket 调用发起过，这次结果作废
      const fresh = response;
      const nextMeta = metaFromResponse(response);
      if (silent && !append) {
        const current = catalog ? get().builtinConnectors : get().myConnectors;
        // #8380：签名比较前先做失败态保留——否则 error 卡片在场时，每轮静默轮询都会因
        // error≠disconnected 判定"内容有变"，反复整表写入同样的内容、白白重渲染。
        const calibrated = preserveFailureState(current, fresh);
        if (
          connectorListSignature(current) === connectorListSignature(calibrated)
          && connectorCacheSignature(current) === connectorCacheSignature(fresh)
          && metaSignature(get().listMeta[bucket]) === metaSignature(nextMeta)
        ) {
          // 早些时候的非静默请求可能已被本次静默请求顶掉，收尾它的 loading 态。
          const markMineLoaded = !catalog && isAuthoritativeMineList(requestParams, nextMeta, append);
          if (
            get().isLoading
            || (catalog && get().catalogListFailed)
            || (markMineLoaded && !get().mineListLoaded)
            || (markMineLoaded && connectorListSignature(get().mineConnectorsFull) !== connectorListSignature(calibrated))
          ) {
            set({
              ...(get().isLoading ? { isLoading: false } : {}),
              ...(catalog ? { catalogListFailed: false } : {}),
              ...(markMineLoaded
                ? {
                    mineListLoaded: true,
                    mineConnectorsFull: preserveFailureState(get().mineConnectorsFull, calibrated),
                  }
                : {}),
            });
          }
          return true;
        }
      }
      set((state) => {
        const previous = catalog ? state.builtinConnectors : state.myConnectors;
        const mergedItems = append
          ? mergeCatalogPages(previous, fresh)
          : silent && requestParams.page && requestParams.page > 1
            ? replaceCatalogPage(previous, fresh, requestParams.page, requestParams.page_size ?? nextMeta.pageSize)
            : fresh;
        // #8380：任何刷新源（快速刷新/切 tab/缓存轮询/重连重拉…）写回时都不得把本地的
        // 连接失败态冲回 disconnected——卡片按钮的 error 态派生自合并视图 connectors，
        // 两处都要用保留后的结果（详见 preserveFailureState 注释）。
        const items = preserveFailureState(previous, mergedItems);
        const fullMineSnapshot = !catalog && isAuthoritativeMineList(requestParams, nextMeta, append)
          ? preserveFailureState(state.mineConnectorsFull, fresh)
          : null;
        return {
          connectors: mergeByName(state.connectors, items),
          ...(catalog ? { builtinConnectors: items } : { myConnectors: items }),
          ...(fullMineSnapshot
            ? { mineListLoaded: true, mineConnectorsFull: fullMineSnapshot }
            : {}),
          listMeta: { ...state.listMeta, [bucket]: nextMeta },
          listParams: paged
            ? { ...state.listParams, [bucket]: requestParams }
            : state.listParams,
          ...(catalog && explicitSourceId ? { catalogSourceId: explicitSourceId } : {}),
          ...(catalog ? { catalogListFailed: false } : {}),
          isLoading: false,
        };
      });
      return true;
    } catch (error) {
      if (listRequestSeq[bucket] !== mySeq) return true;
      if (!silent) {
        set({
          isLoading: false,
          error: error instanceof Error ? error.message : String(error),
          ...(catalog ? { catalogListFailed: true } : {}),
        });
      }
      return false;
    }
  },

  ensureFullMineList: async () => get().loadList('local', { silent: true }),

  loadDetail: async (name: string, options) => {
    // Only fall back to catalogSourceId when the caller omitted sourceId entirely.
    // Explicit `sourceId: undefined` (customize edit) must stay unscoped so the
    // cache key stays a bare name and does not collide with a prior catalogue tab.
    const sourceId =
      options != null && Object.prototype.hasOwnProperty.call(options, 'sourceId')
        ? (typeof options.sourceId === 'string' && options.sourceId.trim()) || undefined
        : get().catalogSourceId || undefined;
    const cacheKey = detailCacheKey(name, sourceId, options?.source);
    if (!options?.refresh && get().detailCache[cacheKey]) return;
    const showId =
      (typeof options?.id === 'string' && options.id.trim()) || name;
    try {
      const detail = await connectorApi.show(showId, {
        sourceId,
        source: isEnterprise() ? options?.source : undefined,
      });
      set((state) => ({
        detailCache: { ...state.detailCache, [cacheKey]: detail },
      }));
    } catch (error) {
      set({ error: error instanceof Error ? error.message : String(error) });
    }
  },

  rememberConnectors: (items) => {
    if (!items.length) return;
    set((state) => ({
      connectors: mergeByName(state.connectors, items),
    }));
  },

  installPackage: async (assetId: string, options) => {
    if (get().busyMap[assetId]) return null;
    set((state) => ({
      busyMap: { ...state.busyMap, [assetId]: 'install' },
      error: null,
      errorCode: null,
    }));
    try {
      const sourceId =
        (typeof options?.sourceId === 'string' && options.sourceId.trim()) ||
        get().catalogSourceId ||
        undefined;
      const versionId =
        typeof options?.versionId === 'string' ? options.versionId.trim() : '';
      const packageName =
        typeof options?.packageName === 'string' ? options.packageName.trim() : '';
      // Enterprise may still resolve version/package from the in-memory catalogue
      // card when the caller only passed assetId (quick actions / pending flow).
      const catalogHint =
        !versionId || !packageName
          ? [...get().connectors, ...get().builtinConnectors, ...get().myConnectors].find(
              (item) => item.id === assetId || item.hubAssetId === assetId,
            )
          : undefined;
      const resolvedVersionId = versionId || catalogHint?.version?.trim() || undefined;
      const resolvedPackageName =
        packageName ||
        catalogHint?.runtimePackageName?.trim() ||
        catalogHint?.name?.trim() ||
        undefined;
      const response = await connectorApi.install(assetId, {
        sourceId,
        versionId: resolvedVersionId,
        packageName: resolvedPackageName,
      });
      const runtimeName = response.item.name;
      const connectResult = response.connect;
      // mcp.install 下载成功后内联 connect；connect_failed 需转成可见错误态，
      // 否则卡片停在未连接且无重试入口（如钉钉缺少 CLI）。
      const connectFailed = connectResult?.type === 'connect_failed';
      let connectState: ConnectorSummary['connectionState'] | null = null;
      let successMessage: string | null = successKey.mcpInstalled;
      if (connectResult?.type === 'connected') {
        connectState = 'connected';
        successMessage = successKey.mcpConnected;
      } else if (connectFailed) {
        connectState = 'error';
        successMessage = null;
      }
      const patchInstalled = (items: ConnectorSummary[]) =>
        items.map((item) =>
          item.id === assetId || item.runtimePackageName === runtimeName
            ? {
                ...item,
                name: runtimeName,
                runtimePackageName: runtimeName,
                installed: true,
                connectionState: connectState ?? item.connectionState,
              }
            : item,
        );
      set((state) => ({
        connectors: patchInstalled(state.connectors),
        builtinConnectors: patchInstalled(state.builtinConnectors),
        myConnectors: patchInstalled(state.myConnectors),
        mineConnectorsFull: patchInstalled(state.mineConnectorsFull),
        detailCache: invalidateDetail(state.detailCache, runtimeName),
        busyMap: { ...state.busyMap, [assetId]: undefined },
        successMessage,
        ...(connectFailed
          ? {
              error: friendlyMcpFailure({
                code: connectResult.code,
                runtime: connectResult.runtime,
                installCmd: connectResult.installCmd,
                command: connectResult.command,
                status: connectResult.status,
                message: connectResult.error,
                name: runtimeName,
              }),
            }
          : {}),
      }));
      // 连接失败时保持 error 态（按钮「重试」）直到用户再次操作：立刻回拉 list 会拿到
      // 后端的 disconnected 快照，把刚写下的失败态覆盖掉，失败反馈就消失了。
      if (!connectFailed) {
        void get().loadList(catalogListFilter(), { silent: true, reuseParams: true });
        void get().loadList('mine', { silent: true, reuseParams: true });
      }
      return response;
    } catch (error) {
      set((state) => ({
        busyMap: { ...state.busyMap, [assetId]: undefined },
        // settle 直接消费 store.error：安装失败也必须写映射好的成品文案，不透后端原文。
        error: friendlyCliError(error, options?.packageName),
        errorCode: failureCodeOf(error),
      }));
      scheduleQuickRefresh(get);
      return null;
    }
  },

  uninstallPackage: async (identifier: string, options?: { sourceId?: string }) => {
    if (get().busyMap[identifier]) return false;
    set((state) => ({
      busyMap: { ...state.busyMap, [identifier]: 'uninstall' },
      error: null,
      noticeMessage: null,
    }));
    try {
      const response = await connectorApi.uninstall(identifier, options);
      // 二期 uninstall 改批量响应：单条调用结果在 results[0]，兼容旧版仍带 item 的后端。
      const result =
        response.results?.find((entry) => entry.id === identifier || entry.package_name === identifier) ??
        response.results?.[0];
      if (response.item === undefined && result && !result.ok) {
        throw new Error(result.error || result.code || i18n.t('connectorMarket.toast.mcpUninstallFailed'));
      }
      const assetId = response.item?.id ?? result?.id ?? identifier;
      const runtimeName = response.item?.name ?? result?.package_name ?? identifier;
      // The payload flag covers the whole request; a per-item applied=false means the
      // runtime still holds the old MCP even though the package is gone.
      const applied = response.applied !== false && result?.applied !== false;
      const keepCatalogCard = (item: ConnectorSummary) =>
        item.id === assetId || item.runtimePackageName === runtimeName
          ? { ...item, installed: false, connectionState: 'disconnected' as const }
          : item;
      set((state) => {
        let detailCache = state.detailCache;
        detailCache = invalidateDetail(detailCache, identifier);
        detailCache = invalidateDetail(detailCache, assetId);
        detailCache = invalidateDetail(detailCache, runtimeName);
        return {
          connectors: state.connectors.map(keepCatalogCard),
          builtinConnectors: state.builtinConnectors.map(keepCatalogCard),
          myConnectors: state.myConnectors.filter((item) => {
            if (isEnterprise() && item.source === 'preset') return true;
            return item.id !== assetId && item.runtimePackageName !== runtimeName;
          }),
          mineConnectorsFull: state.mineConnectorsFull.filter((item) => {
            if (isEnterprise() && item.source === 'preset') return true;
            return item.id !== assetId && item.runtimePackageName !== runtimeName;
          }),
          detailCache,
          busyMap: { ...state.busyMap, [identifier]: undefined },
          successMessage: successKey.mcpUninstalled,
          noticeMessage: applied
            ? null
            : result?.error || response.error || i18n.t('connectorMarket.toast.mcpUninstallPendingReload'),
        };
      });
      void get().loadList(catalogListFilter(), { silent: true, reuseParams: true });
      void get().loadList('mine', { silent: true, reuseParams: true });
      return true;
    } catch (error) {
      set((state) => ({
        busyMap: { ...state.busyMap, [identifier]: undefined },
        error: error instanceof Error ? error.message : String(error),
      }));
      return false;
    }
  },

  uninstallPackages: async (ids, options) => {
    const unique = Array.from(new Set(ids.filter(Boolean)));
    if (!unique.length) return [];
    set((state) => {
      const busyMap = { ...state.busyMap };
      for (const id of unique) busyMap[id] = 'uninstall';
      return { busyMap, error: null, noticeMessage: null };
    });
    try {
      const response = await connectorApi.uninstall(unique, options);
      const results = response.results ?? [];
      const removed = new Set(
        results.filter((entry) => entry.ok).flatMap((entry) => [entry.id, entry.package_name ?? '']),
      );
      // Older single-response backends carry no results; treat the request as all-or-nothing.
      if (!results.length && response.item) {
        removed.add(response.item.id);
        removed.add(response.item.name);
      }
      const isRemoved = (item: ConnectorSummary) => removed.has(item.id) || removed.has(item.runtimePackageName);
      const failed = results.filter((entry) => !entry.ok);
      const pendingRuntime = results.filter((entry) => entry.ok && entry.applied === false);
      // Failures must surface as errors, not as the green "uninstalled" toast.
      const failureText = failed.length
        ? failed
            .map((entry) => `${entry.package_name || entry.id}: ${entry.error || entry.code || ''}`)
            .join('; ')
        : null;
      const pendingText = pendingRuntime.length
        ? pendingRuntime
            .map((entry) => `${entry.package_name || entry.id}: ${entry.error || ''}`)
            .join('; ')
        : null;
      const keepCatalogCard = (item: ConnectorSummary) =>
        isRemoved(item)
          ? { ...item, installed: false, connectionState: 'disconnected' as const }
          : item;
      set((state) => {
        let detailCache = state.detailCache;
        for (const entry of results) {
          if (!entry.ok) continue;
          detailCache = invalidateDetail(detailCache, entry.id);
          if (entry.package_name) detailCache = invalidateDetail(detailCache, entry.package_name);
        }
        const busyMap = { ...state.busyMap };
        for (const id of unique) delete busyMap[id];
        return {
          connectors: state.connectors.map(keepCatalogCard),
          builtinConnectors: state.builtinConnectors.map(keepCatalogCard),
          myConnectors: state.myConnectors.filter((item) => !isRemoved(item)),
          mineConnectorsFull: state.mineConnectorsFull.filter((item) => !isRemoved(item)),
          detailCache,
          busyMap,
          successMessage: removed.size && !failed.length ? successKey.mcpUninstalled : null,
          error: failureText,
          noticeMessage: pendingText,
        };
      });
      void get().loadList(catalogListFilter(), { silent: true, reuseParams: true });
      void get().loadList('mine', { silent: true, reuseParams: true });
      return results;
    } catch (error) {
      set((state) => {
        const busyMap = { ...state.busyMap };
        for (const id of unique) delete busyMap[id];
        return { busyMap, error: error instanceof Error ? error.message : String(error) };
      });
      return unique.map((id) => ({ id, ok: false, error: String(error) }));
    }
  },

  connect: async (name: string, options?: { silentSuccess?: boolean }) => {
    // 发请求前先翻 connecting + 置 busy，让卡片层立刻看到"连接中"占位（基于 connectionState
    // 或 busy 都能判出来，见 mcpState.ts deriveCardState）。旧版只置 busyName 且不翻 connecting，
    // 卡片层读不到中间态。失败时翻 error 让"连失败"可见（旧版静默回到原态，用户分不出没连过 vs 连失败）。
    // 2026-08-21：真正连接成功（本方法/waitAuth/saveCredentialsAndConnect 三处 response.type===
    // 'connected' 分支）都统一 set successMessage，让卡片网格快速连接、Token/CLI授权弹窗、
    // 详情页安装按钮这几个各自独立的调用方不用各自维护本地 toast，一次覆盖全部入口。
    // （#8191 例外：注册后的后台 connect 传 silentSuccess，成功文案由 registerCustom 按
    // 最终结果统一弹一条，避免两条绿 Toast 快速相继弹出、前一条没看清就被顶掉。）
    set((state) => ({
      ...patchConnectionAll(state, name, 'connecting'),
      busyMap: { ...state.busyMap, [name]: 'connect' },
      error: null,
      errorCode: null,
    }));
    try {
      const response = await connectorApi.connect(name);
      // 探测失败时后端不抛异常而是正常返回 connect_failed 响应，结构化失败原因（code/command/
      // status 等）都在响应里（#8356）。旧版把所有非 connected 一律当 credentials_required/
      // auth_required 的"等授权"态静默翻回 disconnected：红色 Toast 不触发、卡片无重试入口，
      // 用户分不清"没连过"还是"连失败了"。这里对齐 install() 内联 connect 的既有处理：
      // 卡片置 error 态 + friendlyMcpFailure 映射友好文案写 error，走顶层红色 Toast 通道。
      const connectFailed = response.type === 'connect_failed';
      if (response.type === 'connected') {
        set((state) => ({
          ...patchConnectionAll(state, name, 'connected'),
          detailCache: invalidateDetail(state.detailCache, name),
          busyMap: { ...state.busyMap, [name]: undefined },
          // silentSuccess：注册后台连接（#8191）的成功文案由 registerCustom 统一弹，避免闪烁顶替。
          ...(options?.silentSuccess ? {} : { successMessage: successKey.mcpConnected }),
        }));
      } else if (connectFailed) {
        set((state) => ({
          ...patchConnectionAll(state, name, 'error'),
          busyMap: { ...state.busyMap, [name]: undefined },
          error: friendlyMcpFailure({
            code: response.code,
            runtime: response.runtime,
            installCmd: response.installCmd,
            command: response.command,
            status: response.status,
            message: response.error,
            name,
          }),
        }));
      } else {
        // credentials_required / auth_required 分支：连接未完成但非失败，回 idle 等用户走弹窗流程。
        set((state) => ({
          ...patchConnectionAll(state, name, 'disconnected'),
          busyMap: { ...state.busyMap, [name]: undefined },
        }));
      }
      // 连接失败时保持 error 态（按钮「重试」）直到用户再次操作：立刻回拉列表会拿到后端的
      // disconnected 快照，把刚写下的失败态覆盖掉，失败反馈就消失了（与 install() 同款处理）。
      if (!connectFailed) {
        scheduleQuickRefresh(get);
      }
      return response;
    } catch (error) {
      set((state) => ({
        ...patchConnectionAll(state, name, 'error'),
        busyMap: { ...state.busyMap, [name]: undefined },
        error: friendlyCliError(error, name),
        errorCode: failureCodeOf(error),
      }));
      scheduleQuickRefresh(get);
      return null;
    }
  },

  disconnect: async (name: string) => {
    set((state) => ({
      busyMap: { ...state.busyMap, [name]: 'disconnect' },
      error: null,
    }));
    try {
      await connectorApi.disconnect(name);
      set((state) => ({
        ...patchConnectionAll(state, name, 'disconnected'),
        detailCache: invalidateDetail(state.detailCache, name),
        busyMap: { ...state.busyMap, [name]: undefined },
      }));
      scheduleQuickRefresh(get);
    } catch (error) {
      set((state) => ({
        busyMap: { ...state.busyMap, [name]: undefined },
        error: error instanceof Error ? error.message : String(error),
        errorCode: failureCodeOf(error),
      }));
      scheduleQuickRefresh(get);
    }
  },

  disconnectMany: async (names) => {
    const unique = Array.from(new Set(names.filter(Boolean)));
    const results: ConnectorBatchResult[] = [];
    for (const name of unique) {
      const current = get().connectors.find((connector) => connector.name === name)?.connectionState;
      if (current !== 'connected' && current !== 'connecting') {
        results.push({ id: name, ok: true, skipped: true });
        continue;
      }
      await get().disconnect(name);
      const next = get().connectors.find((connector) => connector.name === name)?.connectionState;
      results.push(
        next === 'disconnected'
          ? { id: name, ok: true }
          : { id: name, ok: false, code: 'MCP_DISCONNECT_FAILED', error: get().error ?? '' },
      );
    }
    return results;
  },

  connectMany: async (names) => {
    const unique = Array.from(new Set(names.filter(Boolean)));
    const results: ConnectorBatchResult[] = [];
    for (const name of unique) {
      const current = get().connectors.find((connector) => connector.name === name)?.connectionState;
      if (current === 'connected') {
        results.push({ id: name, ok: true, skipped: true });
        continue;
      }
      const response = await get().connect(name, { silentSuccess: true });
      if (!response) {
        results.push({ id: name, ok: false, error: get().error ?? '' });
      } else if (response.credentialsRequired || response.type === 'auth_required') {
        results.push({ id: name, ok: false, code: 'MCP_AUTH_REQUIRED', error: '' });
      } else {
        results.push({ id: name, ok: response.type === 'connected' });
      }
    }
    // Batch connect has no per-card auth modal; surface the unfinished items once.
    const failed = results.filter((entry) => !entry.ok);
    if (failed.length) {
      set({
        error: i18n.t('connectorMarket.toast.batchConnectIncomplete', {
          names: failed.map((entry) => entry.id).join(', '),
        }),
      });
    }
    return results;
  },

  deleteConnector: async (name: string) => {
    if (get().busyMap[name]) return false;
    set((state) => ({
      busyMap: { ...state.busyMap, [name]: 'delete' },
      error: null,
    }));
    try {
      await connectorApi.deleteCustom(name);
      set((state) => ({
        connectors: state.connectors.filter((c) => c.name !== name),
        builtinConnectors: state.builtinConnectors.filter((c) => c.name !== name),
        myConnectors: state.myConnectors.filter(
          (c) => (isEnterprise() && c.source === 'preset') || c.name !== name,
        ),
        mineConnectorsFull: state.mineConnectorsFull.filter(
          (c) => (isEnterprise() && c.source === 'preset') || c.name !== name,
        ),
        detailCache: invalidateDetail(state.detailCache, name),
        busyMap: { ...state.busyMap, [name]: undefined },
      }));
      scheduleQuickRefresh(get);
      return true;
    } catch (error) {
      set((state) => ({
        busyMap: { ...state.busyMap, [name]: undefined },
        error: error instanceof Error ? error.message : String(error),
        errorCode: failureCodeOf(error),
      }));
      scheduleQuickRefresh(get);
      return false;
    }
  },

  waitAuth: async (name: string, stepIndex: number) => {
    // CLI OAuth 多步授权推进的续接请求，本质还是"正在连接"，busyKind 用 'connect'。
    set((state) => ({
      ...patchConnectionAll(state, name, 'connecting'),
      busyMap: { ...state.busyMap, [name]: 'connect' },
    }));
    try {
      const response = await connectorApi.waitAuth(name, stepIndex);
      if (response.type === 'connected') {
        set((state) => ({
          ...patchConnectionAll(state, name, 'connected'),
          detailCache: invalidateDetail(state.detailCache, name),
          busyMap: { ...state.busyMap, [name]: undefined },
          successMessage: successKey.mcpConnected,
        }));
      } else {
        set((state) => ({ busyMap: { ...state.busyMap, [name]: undefined } }));
      }
      scheduleQuickRefresh(get);
      return response;
    } catch (error) {
      set((state) => ({
        ...patchConnectionAll(state, name, 'error'),
        busyMap: { ...state.busyMap, [name]: undefined },
        error: friendlyCliError(error, name),
      }));
      scheduleQuickRefresh(get);
      return null;
    }
  },

  startOAuth: async (name: string) => {
    try {
      return await connectorApi.startOAuth(name);
    } catch (error) {
      set((state) => ({
        ...patchConnectionAll(state, name, 'error'),
        busyMap: { ...state.busyMap, [name]: undefined },
        error: friendlyCliError(error, name),
      }));
      scheduleQuickRefresh(get);
      return null;
    }
  },

  cancelConnectAction: async (name: string) => {
    // 用户主动放弃连接/授权（误操作想重走 OAuth、等太久等）：先通知后端把 hold-open 的
    // mcp.connect/mcp.wait_auth 收尾成 cancelled（杀掉挂起的 CLI 授权进程、回滚 connecting
    // 记录），再本地释放 busy；取消失败也不影响本地收摊（后端取消幂等，下次 connect 会自动
    // 清掉残留标记），错误只走顶层 Toast。
    // 只有连接/授权确实在进行中（busy 或 connecting）才把卡片回落 disconnected：取消晚到、
    // 或用户对已连接的 MCP 误点取消时，不能把已连好的卡片翻回未连接。
    const state = get();
    const current = state.connectors.find((c) => c.name === name);
    const isInflight = !!state.busyMap[name] || current?.connectionState === 'connecting';
    try {
      await connectorApi.cancelConnect(name);
    } catch (error) {
      set({
        error: error instanceof Error ? error.message : String(error),
      });
    }
    set((s) => ({
      ...(isInflight ? patchConnectionAll(s, name, 'disconnected') : {}),
      detailCache: isInflight ? invalidateDetail(s.detailCache, name) : s.detailCache,
      busyMap: { ...s.busyMap, [name]: undefined },
    }));
    scheduleQuickRefresh(get);
  },

  registerCustom: async (params, options) => {
    // 1) 立即插一张"连接中"占位卡片（同步，函数是 async 但这段跑在第一个 await 之前，调用方
    // 哪怕不 await 这个 Promise 也能马上看到）。占位卡只填得出 name/displayName（=name），其他
    // 字段后端还没下发，用合理默认值占位：source=customize（自定义注册的必然归属"我的"）、
    // connectionState=connecting、icon/description 留空。
    // RPC 完成后 loadList 会用真实数据覆盖。
    const placeholder: ConnectorSummary = {
      id: params.name,
      name: params.name,
      runtimePackageName: params.name,
      displayName: params.name,
      description: '',
      category: 'custom',
      integrationType: params.transport === 'stdio' ? 'stdio-mcp' : 'remote-mcp',
      connectionState: 'connecting',
      hasBundledSkills: false,
      source: 'customize',
      installed: true,
    };
    // 占位卡只可能是 customize（register_custom 只用来注册自定义 MCP），只插进 myConnectors +
    // 合并视图 connectors，不碰 builtinConnectors（customize 恒不出现在 filter=builtin 的结果里）。
    set((state) => ({
      connectors: state.connectors.some((c) => c.name === params.name)
        ? state.connectors.map((c) => (c.name === params.name ? placeholder : c))
        : [...state.connectors, placeholder],
      myConnectors: state.myConnectors.some((c) => c.name === params.name)
        ? state.myConnectors.map((c) => (c.name === params.name ? placeholder : c))
        : [...state.myConnectors, placeholder],
      mineConnectorsFull: state.mineConnectorsFull.some((c) => c.name === params.name)
        ? state.mineConnectorsFull.map((c) => (c.name === params.name ? placeholder : c))
        : state.mineListLoaded
          ? [...state.mineConnectorsFull, placeholder]
          : state.mineConnectorsFull,
      error: null,
      successMessage: null,
    }));

    // 2) mcp.register_custom 本身仅落盘不连接（接口文档 §5.6："填表 → register_custom →
    //   registered（仅落盘，秒回）→ mcp.connect → connected"）。2026-08-20 用户明确要求：注册
    //   成功后紧接着真正调一次 connect，不要在没有真实连接的情况下就把卡片/Toast 冒充成"已连接"
    //   （旧版就是这个 bug：不看响应 type，请求一成功就无条件 patch 成 'connected'）。
    //   直接复用 connect() action 而不是在这里重新实现一遍 connecting/connected/error 状态机+
    //   busyMap+friendlyCliError 兜底——connect() 失败时会自己把 store.error 写成友好文案，走
    //   顶层已有的红色 Toast 通道；这里只需要另外补一条独立的绿色"已创建成功"Toast，不用拼一条
    //   大字符串（两条 Toast 各管各的，成功/失败原因分别展示更清楚）。
    try {
      const response = await connectorApi.registerCustom(params);
      // 12422：保存成功即改变连接器配置，立刻失效 detail 缓存——connect 已后台化（#8191），
      // 不能再等连接结果；且连接未成功时旧缓存也会让详情页与编辑表单回填到修改前的数据。
      set((state) => ({ detailCache: invalidateDetail(state.detailCache, params.name) }));
      // #8191：connect 后台化——保存路径只 await register_custom（仅落盘、百毫秒级秒回）。
      // 旧版在这里同步 await connect()：stdio 握手超时最长 60s、CLI OAuth hold-open 最长
      // 10min，期间注册页确认按钮一直"创建中"且吞点击，用户感知"保存不起"。后台化后：
      // 保存成功的即时反馈由"返回列表页 + 占位卡连接中"承担（connect() 同步段随即置
      // busyMap，卡片无缝显示"连接中"）；绿 Toast 只弹一条、延迟到后台连接出结果再定
      // 文案——快连场景（http 秒连）若保存时先弹"已创建成功"，会立刻被"连接成功"顶掉，
      // 第一条根本看不清。延迟 Toast 的前置条件：connecting 态卡片所有操作按钮隐藏
      // （mcpState 契约），窗口期内用户无法插入第二次操作，提示不会交错。
      // silentSuccess 抑制 connect() 自带的成功 Toast，由这里按结果
      // 统一弹：connected → "已创建/已更新并连接成功"；等授权/凭证（秒回但未连上）→
      // "已创建/已保存成功"（编辑与创建共用本 action，文案按 isEdit 区分，#8214）；
      // connect_failed / cancelled → 不弹绿 Toast（失败已有红 Toast + error 态"重试"，
      // #8356/#8380；取消是用户主动行为）。Token/CLI 授权弹窗由列表页本地 state 驱动、
      // 卡片"连接"按钮触发，注册路径本就不驱动它，行为不变。
      void get()
        .connect(params.name, { silentSuccess: true })
        .then((connectResult) => {
          if (!connectResult) return; // 传输层异常：connect() 已写红 Toast
          if (connectResult.type === 'connected') {
            set({ successMessage: options?.isEdit ? successKey.mcpUpdatedAndConnected : successKey.mcpCreatedAndConnected });
          } else if (connectResult.type !== 'connect_failed' && connectResult.type !== 'cancelled') {
            set({ successMessage: options?.isEdit ? successKey.mcpUpdated : successKey.mcpCreated });
          }
        })
        // connect() 自身全捕获、不会 reject（异常返回 null）；这里只兜底 then 回调内的意外异常，避免未处理拒绝。
        .catch((err) => {
          console.error('[registerCustom] background connect failed', err);
        });
      void get().loadList('mine', { reuseParams: true });
      return response;
    } catch (error) {
      set((state) => ({
        connectors: patchConnection(state.connectors, params.name, 'error'),
        myConnectors: patchConnection(state.myConnectors, params.name, 'error'),
        mineConnectorsFull: patchConnection(state.mineConnectorsFull, params.name, 'error'),
        error: friendlyCliError(error, params.name),
      }));
      void get().loadList('mine', { reuseParams: true });
      return null;
    }
  },

  saveCredentialsAndConnect: async (name: string, tokens: Record<string, string>) => {
    set((state) => ({
      busyMap: { ...state.busyMap, [name]: 'saveCredentials' },
      error: null,
    }));
    try {
      await connectorApi.saveCredentials(name, tokens);
      const response = await connectorApi.connect(name);
      // 探活失败返回 connect_failed 而非抛异常（与 connect() 同契约）：对齐其三件套
      // ——error 态 + 友好文案 + 跳过快速刷新，否则提交 token 失败后零反馈（#8356）。
      const connectFailed = response.type === 'connect_failed';
      if (response.type === 'connected') {
        set((state) => ({
          ...patchConnectionAll(state, name, 'connected'),
          detailCache: invalidateDetail(state.detailCache, name),
          busyMap: { ...state.busyMap, [name]: undefined },
          successMessage: successKey.mcpConnected,
        }));
      } else if (connectFailed) {
        set((state) => ({
          ...patchConnectionAll(state, name, 'error'),
          busyMap: { ...state.busyMap, [name]: undefined },
          error: friendlyMcpFailure({
            code: response.code,
            runtime: response.runtime,
            installCmd: response.installCmd,
            command: response.command,
            status: response.status,
            message: response.error,
            name,
          }),
        }));
      } else {
        set((state) => ({
          ...patchConnectionAll(state, name, 'disconnected'),
          busyMap: { ...state.busyMap, [name]: undefined },
        }));
      }
      if (!connectFailed) {
        scheduleQuickRefresh(get);
      }
      return response;
    } catch (error) {
      set((state) => ({
        ...patchConnectionAll(state, name, 'error'),
        busyMap: { ...state.busyMap, [name]: undefined },
        error: friendlyCliError(error, name),
      }));
      scheduleQuickRefresh(get);
      return null;
    }
  },

  clearError: () => set({ error: null, errorCode: null }),
  clearSuccess: () => set({ successMessage: null }),
  clearNotice: () => set({ noticeMessage: null }),
}));

// TEMP DEBUG（2026-08-18，排查"扩展面板 MCP 列表后端已返回数据但界面不显示"，定位后删除）：
// 挂到 window 方便控制台直接读 store 实时快照，不用装 React DevTools。
// 复现时控制台跑：window.__connectorStore.getState().myConnectors
if (typeof window !== 'undefined') {
  (window as unknown as { __connectorStore?: typeof useConnectorStore }).__connectorStore = useConnectorStore;
}

// success Toast 文案 key——放 store 顶层而不是组件内联，是因为 registerCustom 是 fire-and-reload，
// 成功发生在后台 .then 里，那时组件上下文已经不在了，得用稳定的常量 key 让顶层订阅者去翻译。
const successKey = {
  mcpInstalled: 'connectorMarket.toast.mcpInstalled',
  mcpUninstalled: 'connectorMarket.toast.mcpUninstalled',
  mcpConnected: 'connectorMarket.toast.mcpConnected',
  mcpCreated: 'connectorMarket.toast.mcpCreated',
  mcpCreatedAndConnected: 'connectorMarket.toast.mcpCreatedAndConnected',
  mcpUpdated: 'connectorMarket.toast.mcpUpdated',
  mcpUpdatedAndConnected: 'connectorMarket.toast.mcpUpdatedAndConnected',
};
