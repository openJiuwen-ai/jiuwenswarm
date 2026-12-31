import { matchesAssetName } from '../../features/assetNameSearch';
import {
  CatalogSortSelect,
  CatalogSourceFilterSelect,
  catalogInstalledValue,
  catalogSourceValues,
  type CatalogSortValue,
  type CatalogSourceFilter,
} from '../marketplace/CatalogFilterSelects';
import { catalogCacheOf } from '../../features/catalogCache';
import type { CatalogListParams } from '../../features/equipmentListParams';
import { CatalogCacheNotice } from '../marketplace/CatalogCacheNotice';
import { equipmentListFilter, isPresetConnectorSource } from '../../features/equipmentMarketplace';
import { isEnterprise } from '../../edition';
import { useEnterpriseContext } from '../../services/enterpriseContext';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { RefreshCw } from 'lucide-react';
import { canRegisterCustomConnector } from './connectorPermissions';
// 深引入而非 ../ui barrel：本组件经 esbuild 独立打包进测试
import { LoadingSpinner } from '../ui/LoadingSpinner/LoadingSpinner';
import { useConnectorStore, CONNECTOR_ERROR_TOAST_ID } from '../../stores/connectorStore';
import { usePluginPackageStore } from '../../stores/pluginPackageStore';
import { useSystemPluginStore } from '../../stores/systemPluginStore';
import { localizedText } from '../../types/localized';
import type { SystemPluginSummary } from '../../types/systemPlugin';
import type { ConnectorSourceProvider } from '../../services/connectorApi';
import type { PluginPackageSummary } from '../../types/pluginPackage';
import { MarketCard } from './MarketCard';
import { MyMarketCard } from './MyMarketCard';
import { SystemPluginSwitch } from './SystemPluginSwitch';
import { ConfirmDialog } from './ConfirmDialog';
import { BatchResultDialog } from './BatchResultDialog';
import { systemPluginFailureText } from './systemPluginErrors';
import { EXTENSION_PACKAGE_BUSY } from '../../services/extensionsV2Api';
import { hasOtherEnabledSystemPlugin } from './systemPluginConflict';
import { ConnectTokenModal } from './ConnectTokenModal';
import { CliAuthModal } from './CliAuthModal';
import type { ConnectorConnectResponse, ConnectorSummary } from '../../types/connector';
import {
  deriveCardState,
  derivePluginCardState,
  deriveMcpAvailability,
  nextMcpQuickAction,
} from './mcpState';
import { useClickOutside } from './useClickOutside';
import { usePendingConnectorFlow, PendingConnectorModals } from './usePendingConnectorFlow';
import { PageToolbarSearch, PageHeader, CategoryTabs, Tabs, EmptyState } from '../ui';
import { OfficeSuiteCard } from '../../features/officeAddins/OfficeSuite';
import {
  isOfficeSuiteCategory,
  type SuiteId,
  type SuiteStatus,
  type Suites,
} from '../../features/officeAddins/officeAddins';
import { toast } from '../ui/Toast/toastStore';

export type MarketKind = 'plugin' | 'mcp';
// 应用市场（原 'app' tab）已提升为侧边栏一级入口（AppMarketPage），扩展页不再承载。
export type PluginKind = 'agent' | 'system';
export type TopTab = MarketKind | 'my';
// “我的扩展”二级菜单：插件拆成 Agent 插件、系统插件，与连接器并列。
type MyExtensionTab = PluginKind | 'mcp';

type MyPluginEntry =
  | { kind: 'agent'; pkg: PluginPackageSummary }
  | { kind: 'system'; pkg: SystemPluginSummary };

type BatchResultEntry = {
  id?: string;
  package_name?: string;
  ok?: boolean;
  code?: string;
  error?: string;
  pendingConflict?: boolean;
};

interface BatchFailureDialogState {
  actionKey: string;
  ok: number;
  failed: Array<{ id: string; name: string; reason: string }>;
}
// 状态筛选：'pending' 对应不可用态（插件未安装或MCP未连接/绑定MCP未连接），'available' 对应
// 可用态。2026-08-15 去除全局启用/禁用后不再有第三个"disabled"筛选项，见
// state-model-rectification-v2-remove-global-toggle.md。

interface MarketplacePageProps {
  topTab: TopTab;
  onTopTabChange: (tab: TopTab) => void;
  myKind: MarketKind;
  onMyKindChange: (kind: MarketKind) => void;
  pluginKind: PluginKind;
  onPluginKindChange: (kind: PluginKind) => void;
  onOpenConnectorDetail: (name: string) => void;
  onOpenPluginDetail: (id: string) => void;
  /** 桌面端 Office 加载项套件的状态，网页端为 null（见 ConnectorMarket/index.tsx）。 */
  officeSuites: Suites | null;
  onOpenOfficeSuite: (suite: SuiteId) => void;
  onOpenSystemPluginDetail: (id: string) => void;
  /** "会话使用"点击——跳新会话并顺带打开这个扩展的会话内启用开关，跟详情页顶部"使用"按钮
   * 是同一条 onUseExtension 通道（见 ConnectorMarket/index.tsx），这里需要知道点的是卡片列表
   * 里的哪一个，所以带上 kind/id。 */
  onUse?: (payload: { kind: 'plugin' | 'mcp'; id: string }) => void;
  onCreateManual: () => void;
  onCreateWithSkill: () => void;
  onCreateWithUpload: (kind?: 'plugin' | 'mcp') => void;
  onRegisterCustomMcp: () => void;
  /** 主动刷新当前列表；Hub 目录走后端后台刷新，不阻塞 UI。 */
  onRefresh: () => Promise<void>;
  /** 点击刷新时递增，用于重跑带搜索词的直连查询。 */
  refreshNonce: number;
  /** False while the socket is down or the client declaration is not ready yet. */
  canLoad?: boolean;
  /** Enterprise multi-source catalogue tabs (D-08). Personal edition leaves empty. */
  connectorSources?: ConnectorSourceProvider[];
  selectedConnectorSourceId?: string;
  onConnectorSourceChange?: (sourceId: string) => void;
  /** Enterprise only: sources-providers is still in flight. Personal edition leaves false. */
  connectorSourcesLoading?: boolean;
  /** Enterprise only: sources-providers failed. Personal edition leaves false. */
  connectorSourcesError?: boolean;
  onRetryConnectorSources?: () => void;
}

/** 服务端分页每页数量。 */
const CATALOG_PAGE_SIZE = 30;
/** 目录默认排序；与来源筛选一样，切页签时恢复。 */
const DEFAULT_CATALOG_SORT: CatalogSortValue = { sort_by: 'hot_score', order: 'desc' };
/** Fallback metadata for test harnesses that stub the stores without pagination state. */
const EMPTY_LIST_META = {
  total: 0,
  page: 1,
  pageSize: CATALOG_PAGE_SIZE,
  hasMore: false,
  degraded: false,
  truncated: false,
  categories: [] as Array<{ category: string; count: number }>,
};
/** 触底判定余量：距滚动底部不足该像素即视为到底。 */
const LOAD_MORE_THRESHOLD_PX = 40;


/** 系统插件与 Agent 插件可能同 id，批量选择键加前缀区分。 */
function systemSelectId(pkg: { id: string }): string {
  return `system:${pkg.id}`;
}

export function MarketplacePage({
  topTab,
  onTopTabChange,
  myKind,
  onMyKindChange,
  pluginKind,
  onPluginKindChange,
  onOpenConnectorDetail,
  onOpenPluginDetail,
  officeSuites,
  onOpenOfficeSuite,
  onOpenSystemPluginDetail,
  onUse,
  onCreateManual,
  onCreateWithSkill,
  onCreateWithUpload,
  onRegisterCustomMcp,
  onRefresh,
  refreshNonce,
  canLoad = true,
  connectorSources = [],
  selectedConnectorSourceId = '',
  onConnectorSourceChange,
  connectorSourcesLoading = false,
  connectorSourcesError = false,
  onRetryConnectorSources,
}: MarketplacePageProps) {
  const { t, i18n } = useTranslation();
  const enterpriseEdition = isEnterprise();
  const enterpriseContext = useEnterpriseContext();
  const canRegisterCustom = canRegisterCustomConnector(
    enterpriseEdition,
    enterpriseContext?.selected?.allow_custom_connector,
  );

  const systemPluginTags = (pkg: SystemPluginSummary): string[] => {
    const source = pkg.source === 'hub'
      ? t('connectorMarket.systemPlugin.sourceHub')
      : pkg.source === 'builtin'
        ? t('connectorMarket.sourceFilter.builtin')
        : pkg.source === 'local'
          ? t('connectorMarket.systemPlugin.sourceLocal')
          : '';
    const isBundle = pkg.kind === 'bundle';
    const status = isBundle
      ? t(`connectorMarket.systemPlugin.overall.${pkg.overallStatus ?? 'not-installed'}`)
      : t(
        pkg.active
          ? 'connectorMarket.systemPlugin.statusActive'
          : pkg.installed
            ? pkg.enabled
              ? 'connectorMarket.systemPlugin.statusInstalled'
              : 'connectorMarket.systemPlugin.statusDisabled'
            : 'connectorMarket.systemPlugin.statusAvailable',
      );
    return Array.from(new Set([
      t('connectorMarket.systemPlugin.badge'),
      ...(isBundle
        ? [
          t('connectorMarket.systemPlugin.bundleBadge'),
          t('connectorMarket.systemPlugin.bundleMembers', { count: pkg.membersCount ?? 0 }),
        ]
        : []),
      source,
      status,
      ...pkg.tags.map((tag) => localizedText(tag, i18n.language)),
    ].filter((tag): tag is string => Boolean(tag))));
  };

  const [category, setCategory] = useState<string>('all');
  const [pluginCategory, setPluginCategory] = useState<string>('all');
  const [query, setQuery] = useState('');
  const [appliedQuery, setAppliedQuery] = useState('');
  const [sourceFilter, setSourceFilter] = useState<CatalogSourceFilter>('all');
  const [sortValue, setSortValue] = useState<CatalogSortValue>(DEFAULT_CATALOG_SORT);
  const effectiveSortValue = useMemo<CatalogSortValue>(() => (
    topTab === 'my' && (sortValue.sort_by === 'hot_score' || sortValue.sort_by === 'install_count')
      ? { sort_by: 'update_time', order: 'desc' }
      : sortValue
  ), [topTab, sortValue]);
  const [selectionMode, setSelectionMode] = useState(false);
  const [selectedIds, setSelectedIds] = useState<Set<string>>(() => new Set());
  const [batchAction, setBatchAction] = useState<'delete' | 'enable' | 'disable' | null>(null);
  const [batchFailureDialog, setBatchFailureDialog] = useState<BatchFailureDialogState | null>(null);
  const [batchRunning, setBatchRunning] = useState(false);
  const [loadingMore, setLoadingMore] = useState(false);
  const [createMenuOpen, setCreateMenuOpen] = useState(false);
  const [refreshing, setRefreshing] = useState(false);
  const [checkingSystemInstallId, setCheckingSystemInstallId] = useState<string | null>(null);
  const [pendingSystemInstallId, setPendingSystemInstallId] = useState<string | null>(null);
  const createMenuRef = useRef<HTMLDivElement>(null);
  useClickOutside(createMenuRef, () => setCreateMenuOpen(false));
  const scrollRef = useRef<HTMLDivElement>(null);
  const marketSentinelRef = useRef<HTMLDivElement | null>(null);

  const [tokenTarget, setTokenTarget] = useState<{
    name: string;
    displayName: string;
    icon?: string;
    response: ConnectorConnectResponse;
  } | null>(null);
  const [authTarget, setAuthTarget] = useState<{ name: string; response: ConnectorConnectResponse } | null>(null);

  // connectors：合并视图，按 name 查找/枚举全部已知 MCP 用（mcpCardStates、handleConnectorQuickAdd
  // 的 .find）；builtinConnectors/myConnectors：后端已经按 filter 分好的两份原始列表，"MCP广场"/
  // "我的MCP"两个 tab 分别直接渲染，不再需要前端按 source 二次过滤（见 connectorStore.ts 头注释，
  // 2026-08-17 按 MCP 接口文档 v2 改造，"我的 vs 广场只看 source"的旧结论已作废）。
  const connectors = useConnectorStore((s) => s.connectors);
  const builtinConnectors = useConnectorStore((s) => s.builtinConnectors);
  const myConnectors = useConnectorStore((s) => s.myConnectors);
  const connectAction = useConnectorStore((s) => s.connect);
  const cancelConnectAction = useConnectorStore((s) => s.cancelConnectAction);
  const installConnector = useConnectorStore((s) => s.installPackage);
  const busyMap = useConnectorStore((s) => s.busyMap);
  const connectorIsLoading = useConnectorStore((s) => s.isLoading);
  const catalogListFailed = useConnectorStore((s) => s.catalogListFailed);
  const catalogSourceId = useConnectorStore((s) => s.catalogSourceId);
  const connectorListMeta = useConnectorStore((s) => s.listMeta) ?? {
    catalog: EMPTY_LIST_META,
    mine: EMPTY_LIST_META,
  };
  const loadConnectorList = useConnectorStore((s) => s.loadList);
  const uninstallConnectors = useConnectorStore((s) => s.uninstallPackages);
  const connectConnectors = useConnectorStore((s) => s.connectMany);
  const disconnectConnectors = useConnectorStore((s) => s.disconnectMany);
  const clearConnectorError = useConnectorStore((s) => s.clearError);
  const clearConnectorSuccess = useConnectorStore((s) => s.clearSuccess);

  // packages/localPackages：现在跟 MCP 侧一样由后端 filter 参数分好（builtin/local，见
  // ConnectorMarket/index.tsx 的 load() 和 pluginPackageStore.ts 头注释），"插件广场"用
  // packages（filter='builtin'），"我的插件"用 localPackages（filter='local'）——之前"插件广场"
  // 传 undefined 拿混合列表、靠前端 pkg.source 二次过滤是遗留写法，2026-08-19 对齐 MCP 侧改掉。
  const packages = usePluginPackageStore((s) => s.packages);
  const localPackages = usePluginPackageStore((s) => s.localPackages);
  const pluginListMeta = usePluginPackageStore((s) => s.listMeta) ?? {
    packages: EMPTY_LIST_META,
    mine: EMPTY_LIST_META,
  };
  const loadPluginList = usePluginPackageStore((s) => s.loadList);
  const uninstallPlugins = usePluginPackageStore((s) => s.uninstallMany);
  const pluginInstallingIds = usePluginPackageStore(s => s.installingIds);
  const installed = usePluginPackageStore((s) => s.installed);
  const pluginConnectionStateMap = usePluginPackageStore((s) => s.connectionStateMap);
  const installPlugin = usePluginPackageStore((s) => s.install);
  const pluginIsLoading = usePluginPackageStore((s) => s.isLoading);
  const pluginInstallPendingMap = usePluginPackageStore((s) => s.installPendingMap);
  const clearPluginInstallPending = usePluginPackageStore((s) => s.clearInstallPending);
  const discardImportedPlugin = usePluginPackageStore((s) => s.discardImported);
  const clearPluginError = usePluginPackageStore((s) => s.clearError);
  const clearPluginSuccess = usePluginPackageStore((s) => s.clearSuccess);

  const systemCatalog = useSystemPluginStore((s) => s.catalog);
  const systemMine = useSystemPluginStore((s) => s.mine);
  const systemBusyIds = useSystemPluginStore((s) => s.busyIds);
  const systemInstallingIds = useSystemPluginStore((s) => s.installingIds);
  const systemLoading = useSystemPluginStore((s) => s.loading);
  const systemListMeta = useSystemPluginStore((s) => s.listMeta);
  const loadSystemCatalog = useSystemPluginStore((s) => s.loadCatalog);
  const loadSystemMine = useSystemPluginStore((s) => s.loadMine);
  const installSystemPlugin = useSystemPluginStore((s) => s.install);
  const uninstallSystemPlugins = useSystemPluginStore((s) => s.uninstallMany);
  const setSystemPluginEnabled = useSystemPluginStore((s) => s.setEnabled);
  const setSystemPluginEnabledMany = useSystemPluginStore((s) => s.setEnabledMany);
  const clearSystemError = useSystemPluginStore((s) => s.clearError);

  const systemPluginHeaderAction = (pkg: SystemPluginSummary) => {
    if (!pkg.installed || (pkg.source === 'builtin' && pkg.canToggle !== true)) return undefined;
    const packageId = pkg.packageId || pkg.id;
    const action = pkg.enabled
      ? t('connectorMarket.systemPlugin.disable')
      : t('connectorMarket.systemPlugin.enable');
    return (
      <span data-testid="connector-market-system-plugin-enabled" title={action}>
        <SystemPluginSwitch
          packageId={packageId}
          checked={pkg.enabled}
          disabled={!!systemBusyIds[pkg.id] || !!systemBusyIds[packageId]}
          onChange={(enable) => setSystemPluginEnabled(packageId, enable)}
        />
      </span>
    );
  };

  const requestSystemPluginInstall = async (installId: string, packageId: string) => {
    if (checkingSystemInstallId) return;
    setCheckingSystemInstallId(installId);
    let hasConflict = false;
    try {
      hasConflict = await hasOtherEnabledSystemPlugin(packageId);
    } catch {
      // Conflict discovery is advisory; a transient catalog failure must not block installation.
    } finally {
      setCheckingSystemInstallId(null);
    }
    if (hasConflict) {
      setPendingSystemInstallId(installId);
      return;
    }
    await installSystemPlugin(installId);
  };

  // Server-side search: debounce the input, then refetch page 1 through list.query.
  useEffect(() => {
    const timer = window.setTimeout(() => setAppliedQuery(query.trim()), 400);
    return () => window.clearTimeout(timer);
  }, [query]);

  const handleRefreshClick = async () => {
    if (refreshing) return;
    setRefreshing(true);
    try {
      // Source discovery failed: refresh must retry sources, not the blocked catalogue load.
      if (enterpriseEdition && topTab === 'mcp' && connectorSourcesError) {
        onRetryConnectorSources?.();
        return;
      }
      await onRefresh();
    } finally {
      setRefreshing(false);
    }
  };

  // 派生 MCP 卡片态（见 mcpState.ts）。busy 用 busyMap[name]。这份 map 供下方 MCP 卡片渲染 +
  // statusFilter 共用，避免每个渲染点各自内联判断。
  const mcpCardStates = useMemo(() => {
    const map: Record<string, ReturnType<typeof deriveCardState>> = {};
    for (const c of connectors) {
      map[c.runtimePackageName] = deriveCardState({
        connectionState: c.connectionState,
        busy: busyMap[c.id] ?? busyMap[c.runtimePackageName],
      });
    }
    return map;
  }, [connectors, busyMap]);

  function handleConnectorUpdatePlaceholder() {
    // TODO(mcp.update): wire enterprise upgrade RPC; install on already-installed early-returns.
    toast.open({
      content: t('connectorMarket.card.updateNotSupportedYet'),
      variant: 'info',
      duration: 4,
      testId: 'connector-market-toast',
    });
  }

  async function handleConnectorQuickAdd(identifier: string) {
    const connector = connectors.find((c) => c.id === identifier || c.runtimePackageName === identifier);
    // 已连接不重复 connect；connecting 态也跳过（正在连）。
    // hasUpdate 短路不放在这里：本函数被「我的MCP」与广场共用，「我的MCP」按钮仍是
    // 连接/安装，不能被更新占位挡住。更新 toast 只在广场卡片 onQuickAdd 按 hasUpdate 分流。
    if (!connector) return;
    const cs = mcpCardStates[connector.runtimePackageName];
    const action = nextMcpQuickAction(connector.installed, cs);
    if (action === 'install') {
      const response = await installConnector(connector.id, {
        sourceId: connector.sourceId || selectedConnectorSourceId || undefined,
        versionId: connector.version,
        packageName: connector.runtimePackageName || connector.name,
      });
      const connectResult = response?.connect;
      const connectName = connectResult?.name ?? connector.runtimePackageName;
      if (connectResult?.credentialsRequired) {
        setTokenTarget({
          name: connectName,
          displayName: connector.displayName,
          icon: connector.icon ?? undefined,
          response: connectResult,
        });
      } else if (connectResult?.type === 'auth_required') {
        setAuthTarget({ name: connectName, response: connectResult });
      }
      return;
    }
    if (action !== 'connect') return;
    const name = connector.runtimePackageName;
    const response = await connectAction(name);
    if (!response) return;
    if (response.credentialsRequired) {
      setTokenTarget({ name, displayName: connector.displayName, icon: connector.icon ?? undefined, response });
    } else if (response.type === 'auth_required') {
      setAuthTarget({ name, response });
    }
    // type === 'connected'：connect() 内部已经 set 了 successMessage（2026-08-21 起提升为 store
    // 全局机制，见 connectorStore.ts），顶层 ConnectorMarket/index.tsx 统一订阅弹 Toast，这里不用
    // 再自己维护一份本地 toast。
    // D 类（loopback OAuth）响应的 sentinel 后端还没定（backend-requests.md 需求6），
    // 这里没有对应分支——遇到未知 type 时安全地什么都不做，等后端定下来再接。
  }

  // §1.6.3 卡片网格快速安装的连接续跑：之前 onQuickInstall/onQuickAdd 直接调
  // pluginPackageStore.install()，若返回 pending_connectors 只会静默记进 installPendingMap，
  // 卡片本身没有任何 UI 订阅它，看起来像"点了没反应"、依赖的 MCP 也就永远不会被自动连上
  // （用户 2026-08-19 反馈）。这里补上跟 PluginDetailPage.tsx/ExtensionPickerPanel.tsx 同款的
  // usePendingConnectorFlow 接线：整页共用一个 flow 实例（卡片网格一次只会有一个"进行中"的
  // quick install，串行连接本身也是单队列），用 ref（不用 state）记录这次连接续跑是为哪个插件
  // id 起的——原因同 PluginDetailPage.tsx 的 pendingUseAfterConnectRef：onAllConnected 里要读到
  // 的是"发起连接续跑那一刻"的 id，用 state 会有同一渲染周期内 setState 未生效的陈旧闭包问题。
  const pendingInstallIdRef = useRef<string | null>(null);
  const pluginInstallFlow = usePendingConnectorFlow(
    () => {
      const id = pendingInstallIdRef.current;
      if (!id) return;
      pendingInstallIdRef.current = null;
      clearPluginInstallPending(id, true);
      void installPlugin(id).then((outcome) => {
        // 连接续跑成功后补装仍失败时，上传导入的副本会滞留（mine 不展示且占住 id）；
        // discardImported 只对本次上传标记过的 id 生效，普通安装不受影响。
        if (outcome.status === 'failed') void discardImportedPlugin(id, { silent: true });
      });
    },
    () => {
      // 依赖 connector 自动连接失败/被取消：清掉这条 pending 记录。不清的话下面这个 effect 会
      // 立刻再匹配到它、又 start() 一遍——尤其是以前 deps 里带着 pluginInstallFlow.active 时，
      // flow 一结束 active 变 false 就重新触发，直接死循环狂打 mcp.connect（2026-08-31 修）。
      const id = pendingInstallIdRef.current;
      pendingInstallIdRef.current = null;
      if (!id) return;
      clearPluginInstallPending(id);
      // pending 的包尚 installed=false、在「我的」里不可见；中止后若不回滚，它既用不了也挡住
      // 下次上传（already exists）。仅回滚本次上传导入的副本，见 store.discardImported。
      void discardImportedPlugin(id);
    },
  );

  useEffect(() => {
    if (pluginInstallFlow.active) return;
    const entry = Object.entries(pluginInstallPendingMap).find(([, names]) => names && names.length > 0);
    if (!entry) return;
    const [id, names] = entry;
    pendingInstallIdRef.current = id;
    pluginInstallFlow.start(names!);
    // deps 不放 pluginInstallFlow.active：flow 成功/失败收尾都会改写 pluginInstallPendingMap
    // （onAllConnected→clearPluginInstallPending、onAborted→clearPluginInstallPending），靠 map
    // 变化重新驱动就够了；放 active 反而会在 flow 中止时立刻重启，造成死循环。
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [pluginInstallPendingMap]);

  // Loading a new search/filter resets the store's listMeta immediately, which would
  // unmount the category tabs and pop them back when the response lands. Keep the last
  // settled facets while loading so the tab row stays stable.
  const [lastCategoryFacets, setLastCategoryFacets] = useState<
    Record<'mcp' | 'agent' | 'system', Array<{ category: string; count: number }>>
  >({
    mcp: EMPTY_LIST_META.categories,
    agent: EMPTY_LIST_META.categories,
    system: EMPTY_LIST_META.categories,
  });
  const connectorCategories = connectorListMeta.catalog.categories;
  const pluginCategories = pluginListMeta.packages.categories;
  const systemCategories = systemListMeta?.catalog?.categories ?? EMPTY_LIST_META.categories;
  const stableMcpFacets =
    connectorIsLoading && connectorCategories.length === 0 ? lastCategoryFacets.mcp : connectorCategories;
  const stablePluginFacets =
    pluginIsLoading && pluginCategories.length === 0 ? lastCategoryFacets.agent : pluginCategories;
  const stableSystemFacets =
    systemLoading && systemCategories.length === 0 ? lastCategoryFacets.system : systemCategories;

  useEffect(() => {
    setLastCategoryFacets((prev) => {
      const next = {
        mcp: connectorIsLoading && connectorCategories.length === 0 ? prev.mcp : connectorCategories,
        agent: pluginIsLoading && pluginCategories.length === 0 ? prev.agent : pluginCategories,
        system: systemLoading && systemCategories.length === 0 ? prev.system : systemCategories,
      };
      return next.mcp === prev.mcp && next.agent === prev.agent && next.system === prev.system ? prev : next;
    });
  }, [connectorCategories, connectorIsLoading, pluginCategories, pluginIsLoading, systemCategories, systemLoading]);

  // 分类 tab 由服务端 facet 驱动：命名分类原样展示，空分类（category=""）归入"其他"。
  const categoryTabs = useMemo(
    () =>
      buildCategoryTabs(
        stableMcpFacets,
        t('connectorMarket.categories.all'),
        t('connectorMarket.categories.other'),
        (key) => t(`connectorMarket.categories.${key}`, key),
      ),
    [stableMcpFacets, t],
  );

  const pluginCategoryTabs = useMemo(
    () =>
      buildCategoryTabs(
        stablePluginFacets,
        t('connectorMarket.categories.all'),
        t('connectorMarket.categories.other'),
        (key) => t(`connectorMarket.categories.${key}`, key),
      ),
    [stablePluginFacets, t],
  );

  const systemCategoryTabs = useMemo(
    () =>
      buildCategoryTabs(
        stableSystemFacets,
        t('connectorMarket.categories.all'),
        t('connectorMarket.categories.other'),
        (key) => t(`connectorMarket.categories.${key}`, key),
      ),
    [stableSystemFacets, t],
  );

  // 列表内容、过滤（来源/分类/搜索）与排序都由服务端完成，这里只按当前 tab 取对应桶。
  // Source options and ranking sorts differ per scope; a tab switch starts from the
  // defaults instead of carrying the previous tab's filters or order.
  useEffect(() => {
    setSourceFilter('all');
    setSortValue(DEFAULT_CATALOG_SORT);
    setCategory('all');
  }, [topTab, myKind, pluginKind]);

  // Agent and system catalogues have different category sets; do not carry a
  // selection across the sub-tabs.
  useEffect(() => {
    setPluginCategory('all');
  }, [pluginKind]);

  const filteredConnectors = useMemo(() => {
    if (topTab === 'my' ? myKind !== 'mcp' : topTab !== 'mcp') return [];
    return topTab === 'my' ? myConnectors : builtinConnectors;
  }, [builtinConnectors, myConnectors, topTab, myKind]);

  const filteredPlugins = useMemo(() => {
    if (topTab === 'my') {
      if (myKind !== 'plugin' || pluginKind !== 'agent') return [];
      return localPackages;
    }
    if (topTab !== 'plugin' || pluginKind !== 'agent') return [];
    return packages;
  }, [localPackages, packages, topTab, myKind, pluginKind]);

  const isAgentPluginTab =
    (topTab === 'plugin' && pluginKind === 'agent')
    || (topTab === 'my' && myKind === 'plugin' && pluginKind === 'agent');
  const isSystemPluginTab =
    (topTab === 'plugin' && pluginKind === 'system')
    || (topTab === 'my' && myKind === 'plugin' && pluginKind === 'system');
  // Built-in system plugins are not listed in the frontend; hide the source option too.
  const builtinSourceSupported = !isSystemPluginTab;

  // 桌面端 Office 加载项套件：状态接口每列出一个套件就出一张本地卡片，置顶，不依赖 Hub。
  // 不是插件包（安装发生在本机系统和 Office 里，不在 agent 服务端），但跟插件卡片走同一套
  // 搜索/安装状态/分类筛选；已安装的同时出现在"我的扩展 / 插件"里。
  // 加载项只属于本机（相当于来源 local），来源筛选选中 builtin/hub/preset 时不展示，
  // 避免看起来像内置或市场插件。
  const officeCards = useMemo(() => {
    if (!officeSuites || !isAgentPluginTab) return [];
    if (topTab === 'my') {
      if (sourceFilter !== 'all' && sourceFilter !== 'local') return [];
    } else if (sourceFilter === 'builtin' || sourceFilter === 'hub') {
      return [];
    }
    return (Object.entries(officeSuites) as [SuiteId, SuiteStatus][]).filter(([suite, status]) => {
      if (topTab === 'my' && !status.installed) return false;
      if (topTab !== 'my' && sourceFilter === 'installed' && !status.installed) return false;
      if (topTab !== 'my' && sourceFilter === 'uninstalled' && status.installed) return false;
      if (topTab !== 'my' && pluginCategory !== 'all') {
        // Office suites carry a fixed named category; the "other" bucket means uncategorized.
        if (pluginCategory === 'other' || !isOfficeSuiteCategory(pluginCategory)) return false;
      }
      return matchesAssetName(query, [t(`officeAddins.suites.${suite}.title`), t(`officeAddins.suites.${suite}.what`)]);
    });
  }, [officeSuites, isAgentPluginTab, topTab, sourceFilter, pluginCategory, query, t]);

  const filteredSystemPlugins = useMemo(() => {
    if (!isSystemPluginTab) return [];
    return topTab === 'my' ? systemMine : systemCatalog;
  }, [isSystemPluginTab, topTab, systemCatalog, systemMine]);

  const filteredMyPlugins = useMemo<MyPluginEntry[]>(() => {
    if (topTab !== 'my' || myKind !== 'plugin') return [];
    if (pluginKind === 'system') {
      return filteredSystemPlugins.map((pkg) => ({ kind: 'system' as const, pkg }));
    }
    return filteredPlugins.map((pkg) => ({ kind: 'agent' as const, pkg }));
  }, [topTab, myKind, pluginKind, filteredPlugins, filteredSystemPlugins]);

  // 当前实际展示的列表，分页条/总数/isEmpty 都基于它算。
  const activeKindForEmpty: MarketKind = topTab === 'my' ? myKind : topTab === 'mcp' ? 'mcp' : 'plugin';
  const activeList =
    topTab === 'my'
      ? myKind === 'mcp'
        ? filteredConnectors
        : filteredMyPlugins
      : topTab === 'mcp'
        ? filteredConnectors
        : pluginKind === 'system'
          ? filteredSystemPlugins
          : filteredPlugins;
  const isEmpty = activeList.length === 0 && officeCards.length === 0;
  const activeCacheItems = topTab === 'my'
    ? myKind === 'mcp'
      ? myConnectors
      : pluginKind === 'system'
        ? systemMine
        : localPackages
    : topTab === 'mcp'
      ? builtinConnectors
      : pluginKind === 'system'
        ? systemCatalog
        : packages;
  // 列表为空时要分清"数据还没回来"和"回来了但真的没有"——非静默 loadList() 会把对应 store 的
  // isLoading 短暂置 true，静默轮询不影响它（见两个 store 的 loadList 实现），用它区分空态文案。
  const activeIsLoading = activeKindForEmpty === 'mcp'
    ? connectorIsLoading
    : topTab === 'my' && myKind === 'plugin'
      ? pluginKind === 'agent' ? pluginIsLoading : systemLoading
      : pluginKind === 'system'
        ? systemLoading
        : pluginIsLoading;

  // 服务端分页：MCP、Agent 插件和系统插件列表都走 page/page_size/has_more。
  const isMcpList = topTab === 'mcp' || (topTab === 'my' && myKind === 'mcp');
  const isAgentPluginList = isAgentPluginTab;
  const isSystemPluginList = isSystemPluginTab;
  const myExtensionTab: MyExtensionTab = myKind === 'mcp' ? 'mcp' : pluginKind;
  const scope = topTab === 'my' ? 'mine' : 'catalog';
  const mcpListFilter = equipmentListFilter('mcp', scope);
  const pluginListFilter: 'plaza' | 'mine' = scope === 'mine' ? 'mine' : 'plaza';
  const listFilter = isMcpList ? mcpListFilter : pluginListFilter;
  // Category tabs only exist on the catalogue tabs; "mine" must not inherit a stale selection.
  const activeCategory = topTab === 'my' || (enterpriseEdition && isMcpList)
    ? 'all'
    : isMcpList
      ? category
      : pluginKind === 'agent' || pluginKind === 'system'
        ? pluginCategory
        : 'all';

  const listParams = useMemo<CatalogListParams>(() => {
    const sourceValues = isSystemPluginTab
      ? (sourceFilter === 'hub' || sourceFilter === 'local' ? [sourceFilter] : ['hub', 'local'])
      : catalogSourceValues(sourceFilter);
    const installed = catalogInstalledValue(sourceFilter);
    return {
      filter: listFilter,
      ...(sourceValues.length > 0 ? { source: sourceValues } : {}),
      ...(installed === undefined ? {} : { installed }),
      ...(activeCategory && activeCategory !== 'all' ? { category: activeCategory } : {}),
      ...(appliedQuery ? { query: appliedQuery } : {}),
      sort_by: effectiveSortValue.sort_by,
      order: effectiveSortValue.order,
      page: 1,
      page_size: CATALOG_PAGE_SIZE,
    };
  }, [
    listFilter,
    sourceFilter,
    isSystemPluginTab,
    activeCategory,
    appliedQuery,
    effectiveSortValue,
  ]);

  // "我的扩展"提供 builtin/local/hub/preset 来源；市场页专用的安装态过滤不能带进来。
  useEffect(() => {
    if (topTab !== 'my') return;
    if (
      sourceFilter === 'installed'
      || sourceFilter === 'uninstalled'
      || (sourceFilter === 'builtin' && !builtinSourceSupported)
    ) {
      setSourceFilter('all');
    }
  }, [topTab, sourceFilter, builtinSourceSupported]);

  const refreshNonceRef = useRef(refreshNonce);
  const systemRefreshNonceRef = useRef(refreshNonce);
  const enterpriseMcpPlaza = enterpriseEdition && topTab === 'mcp';
  const enterpriseCatalogBlocked =
    enterpriseEdition
    && isMcpList
    && topTab !== 'my'
    && (
      connectorSourcesLoading
      || connectorSourcesError
      || (connectorSources.length > 0 && !selectedConnectorSourceId)
    );
  // catalogSourceId is written only after a successful catalogue fetch for that
  // source. Until then the plaza must keep the loading empty state: sources can
  // already be ready while the list effect has not started, and isLoading is
  // still false in that gap.
  const enterpriseCatalogPending =
    enterpriseMcpPlaza
    && !connectorSourcesLoading
    && !connectorSourcesError
    && Boolean(selectedConnectorSourceId)
    && (catalogSourceId ?? null) !== selectedConnectorSourceId
    && !catalogListFailed;
  const enterprisePlazaWaiting =
    enterpriseMcpPlaza
    && (
      !canLoad
      || connectorSourcesLoading
      || connectorIsLoading
      || enterpriseCatalogPending
      || (!connectorSourcesError && connectorSources.length > 0 && !selectedConnectorSourceId)
    );
  const enterprisePlazaFailed =
    enterpriseMcpPlaza
    && !enterprisePlazaWaiting
    && (connectorSourcesError || Boolean(catalogListFailed));
  const retryEnterprisePlaza = () => {
    if (connectorSourcesError) {
      onRetryConnectorSources?.();
      return;
    }
    void loadConnectorList?.(mcpListFilter, {
      params: listParams,
      sourceId: selectedConnectorSourceId || undefined,
      refresh: true,
    });
  };

  useEffect(() => {
    // A request sent while the socket is down or the declaration is pending can
    // only fail; the effect re-runs once `canLoad` turns true.
    if (
      !canLoad
      || (!isMcpList && !isAgentPluginList && !isSystemPluginList)
      || enterpriseCatalogBlocked
    ) return;
    const refresh = isSystemPluginList
      ? refreshNonce !== systemRefreshNonceRef.current
      : refreshNonce !== refreshNonceRef.current;
    if (isSystemPluginList) systemRefreshNonceRef.current = refreshNonce;
    else refreshNonceRef.current = refreshNonce;
    setSelectedIds(new Set());
    const sourceId = enterpriseEdition && isMcpList && topTab !== 'my'
      ? selectedConnectorSourceId || undefined
      : undefined;
    if (isMcpList) {
      void loadConnectorList?.(mcpListFilter, { params: listParams, sourceId, refresh });
    } else if (isAgentPluginList) {
      void loadPluginList?.(pluginListFilter, { params: listParams, refresh });
    } else if (topTab === 'my') {
      void loadSystemMine({ params: listParams, refresh });
    } else {
      void loadSystemCatalog({ params: listParams, refresh });
    }
  }, [
    listParams,
    isMcpList,
    isAgentPluginList,
    isSystemPluginList,
    enterpriseCatalogBlocked,
    refreshNonce,
    canLoad,
    mcpListFilter,
    pluginListFilter,
    enterpriseEdition,
    topTab,
    selectedConnectorSourceId,
    loadConnectorList,
    loadPluginList,
    loadSystemCatalog,
    loadSystemMine,
  ]);

  const serverMeta = isMcpList
    ? connectorListMeta[topTab === 'my' ? 'mine' : 'catalog']
    : isAgentPluginList
      ? pluginListMeta[topTab === 'my' ? 'mine' : 'packages']
      : isSystemPluginList
        ? systemListMeta?.[topTab === 'my' ? 'mine' : 'catalog'] ?? EMPTY_LIST_META
        : EMPTY_LIST_META;
  const hasMoreMarketItems = (isMcpList || isAgentPluginList || isSystemPluginList) && serverMeta.hasMore;

  // 滚动触底改为请求下一页并追加；服务端 has_more 决定是否还有数据。
  const loadMore = useCallback(async () => {
    if (loadingMore || !hasMoreMarketItems) return;
    setLoadingMore(true);
    try {
      const nextParams = { ...listParams, page: (serverMeta.page || 1) + 1 };
      const sourceId = enterpriseEdition && isMcpList && topTab !== 'my'
        ? selectedConnectorSourceId || undefined
        : undefined;
      if (isMcpList) {
        await loadConnectorList?.(mcpListFilter, { params: nextParams, append: true, silent: true, sourceId });
      } else if (isAgentPluginList) {
        await loadPluginList?.(pluginListFilter, { params: nextParams, append: true, silent: true });
      } else if (topTab === 'my') {
        await loadSystemMine({ params: nextParams, append: true, silent: true });
      } else {
        await loadSystemCatalog({ params: nextParams, append: true, silent: true });
      }
    } finally {
      setLoadingMore(false);
    }
  }, [
    loadingMore,
    hasMoreMarketItems,
    listParams,
    serverMeta.page,
    isMcpList,
    isAgentPluginList,
    isSystemPluginList,
    mcpListFilter,
    pluginListFilter,
    loadConnectorList,
    loadPluginList,
    loadSystemCatalog,
    loadSystemMine,
    enterpriseEdition,
    topTab,
    selectedConnectorSourceId,
  ]);

  const visibleConnectors = filteredConnectors;
  const visiblePlugins = filteredPlugins;
  const visibleSystemPlugins = filteredSystemPlugins;
  const visibleMyPlugins = filteredMyPlugins;

  // 批量选择只在"我的扩展"提供；内置资产不可删，系统插件要已安装才可操作。
  const selectableIds = useMemo(() => {
    const ids = new Set<string>();
    if (topTab !== 'my') return ids;
    if (myKind === 'mcp') {
      for (const connector of filteredConnectors) {
        const preset = enterpriseEdition && isPresetConnectorSource(connector.source);
        if (connector.source !== 'built_in' && !preset) ids.add(connector.id);
      }
    } else if (pluginKind === 'agent') {
      for (const pkg of filteredPlugins) {
        if (pkg.installed || pkg.source === 'local') ids.add(pkg.id);
      }
    } else {
      for (const pkg of filteredSystemPlugins) {
        if (pkg.installed && pkg.source !== 'builtin') ids.add(systemSelectId(pkg));
      }
    }
    return ids;
  }, [topTab, myKind, pluginKind, filteredConnectors, filteredPlugins, filteredSystemPlugins, enterpriseEdition]);

  const allSelectableSelected =
    selectableIds.size > 0 && Array.from(selectableIds).every((id) => selectedIds.has(id));

  const toggleSelectAll = useCallback(() => {
    setSelectedIds((current) => {
      const next = new Set(current);
      if (allSelectableSelected) {
        for (const id of selectableIds) next.delete(id);
      } else {
        for (const id of selectableIds) next.add(id);
      }
      return next;
    });
  }, [allSelectableSelected, selectableIds]);

  const toggleSelected = useCallback((id: string) => {
    if (batchRunning) return;
    setSelectedIds((current) => {
      const next = new Set(current);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  }, [batchRunning]);

  // Filtering or searching a full list (notably system plugins) can hide an already
  // selected card. Drop those ids so the batch count never exceeds the visible selection.
  useEffect(() => {
    if (!selectionMode) return;
    setSelectedIds((current) => {
      const next = new Set([...current].filter((id) => selectableIds.has(id)));
      return next.size === current.size ? current : next;
    });
  }, [selectableIds, selectionMode]);

  const exitSelectionMode = useCallback(() => {
    setSelectionMode(false);
    setSelectedIds(new Set());
  }, []);

  // 切换“我的扩展”内的资源类型时退出批量选择，避免把上一类的 id 带到另一类。
  useEffect(() => {
    exitSelectionMode();
  }, [topTab, myKind, pluginKind, exitSelectionMode]);

  // In selection mode a card click toggles; non-deletable cards stay inert.
  const activateCard = (id: string, open: () => void) => () => {
    if (batchRunning) return;
    if (!selectionMode) {
      open();
      return;
    }
    if (selectableIds.has(id)) toggleSelected(id);
  };

  const batchItemId = (
    item: ConnectorSummary | PluginPackageSummary | SystemPluginSummary | MyPluginEntry,
  ): string => {
    if ('pkg' in item) {
      return item.kind === 'system' ? systemSelectId(item.pkg) : item.pkg.id;
    }
    return item.id;
  };

  const selectedMcpConnectors = filteredConnectors.filter((connector) => selectedIds.has(connector.id));
  const selectedAgentPlugins = filteredPlugins.filter((pkg) => selectedIds.has(pkg.id));
  const selectedSystemPlugins = filteredSystemPlugins.filter((pkg) => selectedIds.has(systemSelectId(pkg)));
  const hasTogglableSelection = myKind === 'mcp'
    ? selectedMcpConnectors.length > 0
    : pluginKind === 'system' && selectedSystemPlugins.length > 0;
  const selectedConnectedCount = myKind === 'mcp'
    ? selectedMcpConnectors.filter((connector) =>
        connector.connectionState === 'connected' || connector.connectionState === 'connecting').length
    : pluginKind === 'system'
      ? selectedSystemPlugins.filter((pkg) => pkg.enabled).length
      : 0;
  const batchToggleCount = myKind === 'mcp'
    ? selectedMcpConnectors.length
    : pluginKind === 'system'
      ? selectedSystemPlugins.length
      : 0;

  // Success stays a lightweight toast; failures open a dialog with per-item reasons.
  const batchFailureReason = (entry: BatchResultEntry): string => {
    if (entry.pendingConflict) return t('connectorMarket.batch.failureConflict');
    if (entry.code === EXTENSION_PACKAGE_BUSY) return t('connectorMarket.batch.failureBusy');
    if (entry.code === 'EXTENSION_DEPENDENCY_NOT_MET') return t('connectorMarket.batch.failureDependency');
    if (entry.code === 'EXTENSION_PACKAGE_NOT_INSTALLED') return t('connectorMarket.batch.failureUnavailable');
    if (entry.code === 'MCP_AUTH_REQUIRED') return t('connectorMarket.batch.failureAuthRequired');
    if (entry.error) return systemPluginFailureText(entry.code, entry.error, t);
    return t('connectorMarket.batch.failureUnknown');
  };

  const notifyBatchResult = (
    results: BatchResultEntry[] | undefined,
    actionKey: string,
    labels: Record<string, string> = {},
  ) => {
    if (!results?.length) return;
    const ok = results.filter((entry) => entry.ok).length;
    const failedEntries = results.filter((entry) => !entry.ok);
    const action = t(`connectorMarket.batch.${actionKey}`);
    if (!failedEntries.length) {
      toast.open({
        id: CONNECTOR_ERROR_TOAST_ID,
        content: t('connectorMarket.batch.resultSuccess', { action, count: ok }),
        variant: 'success',
        duration: 3,
        testId: 'connector-market-toast',
        dataVariant: 'success',
      });
      return;
    }
    setBatchFailureDialog({
      actionKey,
      ok,
      failed: failedEntries.map((entry, index) => {
        const id = entry.id || '';
        return {
          id: id || `${index}`,
          name: labels[id] || entry.package_name || id || '-',
          reason: batchFailureReason(entry),
        };
      }),
    });
  };

  const executeBatchAction = async (action: 'delete' | 'enable' | 'disable') => {
    // Batch actions only run on the server-paged catalogues (MCP, Agent and system plugins).
    const page = serverMeta.page || 1;
    // D12：当前页全部删除且不是第 1 页时，回退一页重新拉取。
    const pageItems = activeList.slice((page - 1) * serverMeta.pageSize);
    const clearingPage = action === 'delete'
      && pageItems.length > 0
      && pageItems.every((item) => selectedIds.has(batchItemId(item)));
    const targetPage = clearingPage && page > 1 ? page - 1 : page;
    const sourceId = enterpriseEdition && isMcpList && topTab !== 'my'
      ? selectedConnectorSourceId || undefined
      : undefined;
    if (myKind === 'mcp') {
      let results: BatchResultEntry[] | undefined;
      if (action === 'delete') {
        // 已连接/连接中的先停用再删除，避免删除后运行态仍持有旧连接。
        const connected = selectedMcpConnectors
          .filter((connector) =>
            connector.connectionState === 'connected' || connector.connectionState === 'connecting')
          .map((connector) => connector.runtimePackageName);
        if (connected.length) await disconnectConnectors?.(connected);
        results = await uninstallConnectors?.(
          selectedMcpConnectors.map((connector) =>
            enterpriseEdition && connector.source !== 'hub'
              ? connector.runtimePackageName
              : connector.id,
          ),
          { sourceId },
        );
      } else if (action === 'enable') {
        results = await connectConnectors?.(selectedMcpConnectors.map((connector) => connector.runtimePackageName));
      } else {
        results = await disconnectConnectors?.(selectedMcpConnectors.map((connector) => connector.runtimePackageName));
      }
      const labels: Record<string, string> = {};
      for (const connector of selectedMcpConnectors) {
        const name = connector.displayName || connector.name || connector.runtimePackageName;
        labels[connector.id] = name;
        labels[connector.name] = name;
        labels[connector.runtimePackageName] = name;
      }
      clearConnectorError?.();
      clearConnectorSuccess?.();
      notifyBatchResult(
        results,
        action === 'enable' ? 'connect' : action === 'disable' ? 'disconnect' : 'delete',
        labels,
      );
    } else if (myKind === 'plugin') {
      if (action === 'delete') {
        if (pluginKind === 'agent') {
          if (selectedAgentPlugins.length) {
            const results = await uninstallPlugins?.(selectedAgentPlugins.map((pkg) => pkg.id));
            const labels: Record<string, string> = {};
            for (const pkg of selectedAgentPlugins) {
              const name = localizedText(pkg.displayName, i18n.language) || pkg.id;
              labels[pkg.id] = name;
              labels[pkg.runtimePackageName] = name;
            }
            clearPluginError?.();
            clearPluginSuccess?.();
            notifyBatchResult(results, 'delete', labels);
          }
        } else if (selectedSystemPlugins.length) {
          const results = await uninstallSystemPlugins?.(
            selectedSystemPlugins.map((pkg) => pkg.packageId || pkg.id),
          );
          const labels: Record<string, string> = {};
          for (const pkg of selectedSystemPlugins) {
            const name = localizedText(pkg.displayName, i18n.language) || pkg.packageId || pkg.id;
            labels[pkg.id] = name;
            if (pkg.packageId) labels[pkg.packageId] = name;
          }
          clearSystemError?.();
          notifyBatchResult(results, 'uninstall', labels);
        }
      } else if (pluginKind === 'system' && selectedSystemPlugins.length) {
        const results = await setSystemPluginEnabledMany?.(
          selectedSystemPlugins.map((pkg) => pkg.packageId || pkg.id),
          action === 'enable',
        );
        const labels: Record<string, string> = {};
        for (const pkg of selectedSystemPlugins) {
          const name = localizedText(pkg.displayName, i18n.language) || pkg.packageId || pkg.id;
          labels[pkg.id] = name;
          if (pkg.packageId) labels[pkg.packageId] = name;
        }
        clearSystemError?.();
        notifyBatchResult(results, action, labels);
      }
    }
    exitSelectionMode();
    if (targetPage !== page) {
      const params = { ...listParams, page: targetPage };
      if (isMcpList) await loadConnectorList?.(mcpListFilter, { params, silent: true, sourceId });
      else if (isSystemPluginList) {
        if (topTab === 'my') await loadSystemMine({ params, silent: true });
        else await loadSystemCatalog({ params, silent: true });
      } else await loadPluginList?.(pluginListFilter, { params, silent: true });
    }
  };

  const handleBatchAction = async (action: 'delete' | 'enable' | 'disable') => {
    if (!selectedIds.size || batchRunning) return;
    setBatchAction(null);
    setBatchRunning(true);
    try {
      await executeBatchAction(action);
    } finally {
      setBatchRunning(false);
    }
  };

  const batchConfirm = useMemo(() => {
    if (!batchAction) return null;
    const isSystem = myKind === 'plugin' && pluginKind === 'system';
    if (batchAction === 'delete') {
      if (isSystem) {
        return {
          title: t('connectorMarket.batch.uninstallSystemTitle'),
          message: selectedConnectedCount > 0
            ? t('connectorMarket.batch.uninstallSystemEnabledMessage', { count: selectedIds.size })
            : t('connectorMarket.batch.uninstallSystemMessage', { count: selectedIds.size }),
          confirmLabel: t('connectorMarket.batch.uninstall'),
        };
      }
      return {
        title: t('connectorMarket.batch.deleteTitle'),
        message: selectedConnectedCount > 0
          ? t('connectorMarket.batch.deleteConnectedMessage', { count: selectedIds.size })
          : t('connectorMarket.batch.deleteMessage', { count: selectedIds.size }),
        confirmLabel: t('connectorMarket.batch.delete'),
      };
    }
    if (myKind === 'mcp') {
      const key = batchAction === 'enable' ? 'connect' : 'disconnect';
      return {
        title: t(`connectorMarket.batch.${key}Title`),
        message: t(`connectorMarket.batch.${key}Message`, { count: batchToggleCount }),
        confirmLabel: t(`connectorMarket.batch.${key}`),
      };
    }
    return {
      title: t(`connectorMarket.batch.${batchAction}Title`),
      message: t(`connectorMarket.batch.${batchAction}Message`, { count: batchToggleCount }),
      confirmLabel: t(`connectorMarket.batch.${batchAction}`),
    };
  }, [batchAction, myKind, pluginKind, selectedConnectedCount, selectedIds.size, batchToggleCount, t]);

  const batchResultDialog = useMemo(() => {
    if (!batchFailureDialog) return null;
    const action = t(`connectorMarket.batch.${batchFailureDialog.actionKey}`);
    const failedCount = batchFailureDialog.failed.length;
    const partial = batchFailureDialog.ok > 0;
    return {
      title: t(
        partial ? 'connectorMarket.batch.resultPartialTitle' : 'connectorMarket.batch.resultFailureTitle',
        { action },
      ),
      summary: partial
        ? t('connectorMarket.batch.resultPartialSummary', { ok: batchFailureDialog.ok, failed: failedCount })
        : undefined,
      guide: t(partial ? 'connectorMarket.batch.resultPartialGuide' : 'connectorMarket.batch.resultFailureGuide'),
      items: batchFailureDialog.failed.map((item) => ({
        id: item.id,
        text: t('connectorMarket.batch.resultItem', { name: item.name, reason: item.reason }),
      })),
      closeLabel: t('connectorMarket.batch.resultClose'),
    };
  }, [batchFailureDialog, t]);

  // 第 2 层滚动触底兜底（IntersectionObserver 为主路径）：快速滑动越过哨兵时覆盖。
  const handleListScroll = useCallback(() => {
    const el = scrollRef.current;
    if (!el || !hasMoreMarketItems) return;
    if (el.scrollTop + el.clientHeight >= el.scrollHeight - LOAD_MORE_THRESHOLD_PX) void loadMore();
  }, [hasMoreMarketItems, loadMore]);

  // 第 1 层主路径：底部加载组件（哨兵）进入视口即请求下一页。
  useEffect(() => {
    if (typeof IntersectionObserver === 'undefined') return;
    const root = scrollRef.current;
    const sentinel = marketSentinelRef.current;
    if (!root || !sentinel) return;
    const observer = new IntersectionObserver(
      (entries) => {
        if (entries.some((entry) => entry.isIntersecting)) void loadMore();
      },
      { root, rootMargin: `0px 0px ${LOAD_MORE_THRESHOLD_PX}px 0px` },
    );
    observer.observe(sentinel);
    return () => observer.disconnect();
  }, [hasMoreMarketItems, loadMore]);

  // 第 3 层兜底：一页没撑出滚动条（大屏/卡片较小）时 onScroll 永不触发、哨兵恒在视口内
  // 但 IntersectionObserver 不会再回调（已处于相交态），这里继续请求直到出现滚动条。
  useEffect(() => {
    const el = scrollRef.current;
    if (!el || !hasMoreMarketItems) return;
    if (el.clientHeight === 0 || el.scrollHeight > el.clientHeight) return;
    void loadMore();
  }, [hasMoreMarketItems, loadMore, serverMeta.page]);

  return (
    <div className="relative flex min-h-0 flex-1 flex-col overflow-hidden" data-testid="connector-market-marketplace">
      {/* 固定区（header/toolbar/分类 tab）：page-shell 限宽 1400px 居中，与下方滚动列共用内容线 */}
      <div className="page-shell flex-none">
        <PageHeader
          title={t('connectorMarket.title')}
          subtitle={t('connectorMarket.subtitle')}
          titleTestId="connector-market-marketplace-title"
          subtitleTestId="connector-market-marketplace-subtitle"
        />

        <div className="page-toolbar" data-testid="page-toolbar">
          <div className="flex min-h-[34px] items-stretch">
            <Tabs
              role="tablist"
              wrapperTestId="connector-market-tabs"
              itemTestId="connector-market-tab"
              className="page-tabs"
              value={topTab}
              onChange={onTopTabChange}
              items={[
                // Enterprise hides the plugin plaza; personal keeps plugin / mcp / my.
                ...(enterpriseEdition
                  ? (['mcp', 'my'] as const)
                  : (['plugin', 'mcp', 'my'] as const)
                ).map((tab) => ({
                  value: tab,
                  label: t(tab === 'my' ? 'connectorMarket.tabs.my' : `connectorMarket.tabs.${tab}Market`),
                })),
              ]}
            />
          </div>

          <div className="flex items-center gap-3">
            {isMcpList || isAgentPluginList || isSystemPluginList ? (
              <>
                <CatalogSourceFilterSelect
                  variant={topTab === 'my' ? 'mine' : 'plaza'}
                  value={sourceFilter}
                  onChange={setSourceFilter}
                  showBuiltin={!enterpriseEdition && builtinSourceSupported}
                  showPreset={enterpriseEdition}
                />
                {/* 企业版连接器广场 / 我的扩展不展示排序入口。 */}
                {!enterpriseEdition && (
                  <CatalogSortSelect
                    value={effectiveSortValue}
                    onChange={setSortValue}
                    showRanking={topTab !== 'my'}
                  />
                )}
              </>
            ) : null}
            <PageToolbarSearch
              wrapperTestId="connector-market-search"
              inputTestId="connector-market-search-input"
              value={query}
              onChange={(event) => setQuery(event.target.value)}
              onClear={() => setQuery('')}
              placeholder={topTab === 'my' ? t('common.searchName') : t(`connectorMarket.search.${topTab}`)}
            />
            {topTab === 'my' && selectableIds.size > 0 && (
              <button
                type="button"
                disabled={batchRunning}
                onClick={() => (selectionMode ? exitSelectionMode() : setSelectionMode(true))}
                aria-pressed={selectionMode}
                data-testid="connector-market-batch-manage"
                data-variant={selectionMode ? 'exit' : 'enter'}
                className="h-8 flex-shrink-0 rounded-[16px] px-3 text-xs text-text-muted hover:bg-secondary/40 hover:text-text disabled:opacity-50"
              >
                {t(selectionMode ? 'connectorMarket.batch.exit' : 'connectorMarket.batch.manage')}
              </button>
            )}
            {topTab !== 'my' && (
              <button
                type="button"
                onClick={() => { void handleRefreshClick(); }}
                disabled={refreshing}
                data-testid="connector-market-refresh"
                title={t(refreshing ? 'common.refreshing' : 'common.refresh')}
                aria-label={t(refreshing ? 'common.refreshing' : 'common.refresh')}
                className="inline-flex h-8 w-8 flex-shrink-0 items-center justify-center rounded-[16px] text-text-muted hover:bg-secondary/40 hover:text-text disabled:cursor-not-allowed disabled:opacity-50"
              >
                <RefreshCw className={`h-4 w-4${refreshing ? ' animate-spin' : ''}`} aria-hidden="true" />
              </button>
            )}

            {topTab === 'my' && (myKind === 'plugin' || canRegisterCustom) && (
              <div className="relative" ref={createMenuRef}>
                <button
                  type="button"
                  onClick={() => setCreateMenuOpen((v) => !v)}
                  data-testid="connector-market-create-menu"
                  className="flex items-center justify-center gap-1 h-8 w-[96px] rounded-[16px] text-sm text-text-inverse bg-control-emphasis hover:opacity-80"
                >
                  {t('connectorMarket.create.menuLabel')}
                  <svg
                    className={`w-3.5 h-3.5 transition-transform ${createMenuOpen ? 'rotate-180' : ''}`}
                    fill="none"
                    stroke="currentColor"
                    viewBox="0 0 24 24"
                    strokeWidth={2}
                  >
                    <path strokeLinecap="round" strokeLinejoin="round" d="M19 9l-7 7-7-7" />
                  </svg>
                </button>
                {createMenuOpen && (
                  <div className="dropdown-menu" role="menu" data-testid="connector-market-create-menu-popover">
                    {myKind === 'plugin' ? (
                      <>
                        <MenuItem
                          label={t('connectorMarket.create.manual')}
                          onClick={() => {
                            setCreateMenuOpen(false);
                            onCreateManual();
                          }}
                        />
                        <MenuItem
                          label={t('connectorMarket.create.withSkill')}
                          onClick={() => {
                            setCreateMenuOpen(false);
                            onCreateWithSkill();
                          }}
                        />
                        <MenuItem
                          label={t('connectorMarket.create.withUpload')}
                          onClick={() => {
                            setCreateMenuOpen(false);
                            onCreateWithUpload();
                          }}
                        />
                      </>
                    ) : (
                      <>
                        <MenuItem
                          label={t('connectorMarket.create.registerMcp')}
                          onClick={() => {
                            setCreateMenuOpen(false);
                            onRegisterCustomMcp();
                          }}
                        />
                        {!enterpriseEdition && (
                          <MenuItem
                            label={t('connectorMarket.create.uploadMcp')}
                            onClick={() => {
                              setCreateMenuOpen(false);
                              onCreateWithUpload('mcp');
                            }}
                          />
                        )}
                      </>
                    )}
                  </div>
                )}
              </div>
            )}
          </div>
        </div>
      </div>

      {/* 来源失败但旧卡片仍在时，空态重试不会出现，这里单独给出重试。 */}
      {enterpriseMcpPlaza && connectorSourcesError && !connectorSourcesLoading && !isEmpty && (
        <div className="page-shell">
          <div
            className="flex items-center gap-3 flex-wrap text-sm text-text-muted"
            data-testid="connector-market-sources-error"
          >
            <span>{t('connectorMarket.empty.sourceUnavailable')}</span>
            <button
              type="button"
              onClick={() => onRetryConnectorSources?.()}
              data-testid="connector-market-sources-retry"
              className="h-8 rounded-[16px] border border-border px-3 text-xs text-text hover:bg-secondary/40"
            >
              {t('common.retry')}
            </button>
          </div>
        </div>
      )}

      {/* 企业版连接器广场：与技能广场一致，展示当前目录源页签（单源也显示）。 */}
      {topTab === 'mcp' && connectorSources.length > 0 && (
        <div className="page-shell">
          <div
            className="flex items-center gap-2 flex-wrap min-w-0"
            role="tablist"
            aria-label={t('connectorMarket.sources.tabsLabel')}
            data-testid="connector-market-source-tabs"
          >
            {connectorSources.map((source) => {
              const active = selectedConnectorSourceId === source.source_id;
              return (
                <button
                  key={source.source_id}
                  type="button"
                  role="tab"
                  aria-selected={active}
                  onClick={() => onConnectorSourceChange?.(source.source_id)}
                  className={`px-4 text-sm font-medium ${
                    active
                      ? 'rounded-[8px] bg-secondary h-8 text-text'
                      : 'text-text-muted hover:text-text'
                  }`}
                  data-testid="connector-market-source-tab"
                  data-source-id={source.source_id}
                >
                  {source.display_name?.trim() || source.source_id}
                </button>
              );
            })}
          </div>
        </div>
      )}

      {/* Enterprise connector plaza keeps the 17g layout: source tabs only, no category row. */}
      {!enterpriseEdition && topTab === 'mcp' && categoryTabs.length > 1 && (
        <div className="page-shell">
          <CategoryTabs
            items={categoryTabs}
            value={category}
            onChange={setCategory}
            wrapperTestId="connector-market-category-tabs"
            itemTestId="connector-market-category-tab"
          />
        </div>
      )}

      {/* 我的扩展：插件在二级菜单直接拆成 Agent 插件与系统插件，与连接器并列。 */}
      {topTab === 'my' && (
        <div className="page-shell">
          <CategoryTabs<MyExtensionTab>
            items={
              enterpriseEdition
                ? [{ value: 'mcp', label: t('connectorMarket.tabs.mcp') }]
                : [
                    { value: 'agent', label: t('connectorMarket.tabs.agentPlugin') },
                    { value: 'system', label: t('connectorMarket.tabs.systemPlugin') },
                    { value: 'mcp', label: t('connectorMarket.tabs.mcp') },
                  ]
            }
            value={myExtensionTab}
            onChange={(value) => {
              if (value === 'mcp') {
                onMyKindChange('mcp');
                return;
              }
              onMyKindChange('plugin');
              onPluginKindChange(value);
            }}
            wrapperTestId="connector-market-my-kind-tabs"
            itemTestId="connector-market-my-kind-tab"
          />
        </div>
      )}

      {topTab === 'plugin' && (
        <div className="page-shell">
          <CategoryTabs<PluginKind>
            items={[
              { value: 'agent', label: t('connectorMarket.tabs.agentPlugin') },
              { value: 'system', label: t('connectorMarket.tabs.systemPlugin') },
            ]}
            value={pluginKind}
            onChange={onPluginKindChange}
            wrapperTestId="connector-market-plugin-kind-tabs"
            itemTestId="connector-market-plugin-kind-tab"
          />
        </div>
      )}

      {topTab === 'plugin' && pluginKind === 'agent' && pluginCategoryTabs.length > 1 && (
        <div className="page-shell">
          <CategoryTabs
            items={pluginCategoryTabs}
            value={pluginCategory}
            onChange={setPluginCategory}
            wrapperTestId="connector-market-plugin-category-tabs"
            itemTestId="connector-market-plugin-category-tab"
          />
        </div>
      )}

      {topTab === 'plugin' && pluginKind === 'system' && systemCategoryTabs.length > 1 && (
        <div className="page-shell">
          <CategoryTabs
            items={systemCategoryTabs}
            value={pluginCategory}
            onChange={setPluginCategory}
            wrapperTestId="connector-market-system-category-tabs"
            itemTestId="connector-market-system-category-tab"
          />
        </div>
      )}

      {/* 应用市场（原 'app' tab）入口见侧边栏 AppMarketPage；这里只渲染插件/MCP 列表 */}
          <CatalogCacheNotice cache={catalogCacheOf(activeCacheItems)} />
          <div ref={scrollRef} className="page-scroll min-h-0 flex-1 overflow-y-auto" onScroll={handleListScroll}>
            <div className="card-grid-auto" data-testid="connector-market-card-list">
        {officeCards.map(([suite, status]) => (
          <OfficeSuiteCard key={suite} suite={suite} status={status} onOpen={() => onOpenOfficeSuite(suite)} />
        ))}
        {topTab === 'my'
          ? myKind === 'mcp'
            ? visibleConnectors.map((connector) => {
                const cs = mcpCardStates[connector.runtimePackageName];
                // "我的MCP"卡片列表可达性：customize（我的MCP）恒可达，built_in 一旦不是从未
                // 连接过的 idle 态也可达——见 mcpState.ts deriveMcpAvailability。
                const { installed: mcpInstalled } = deriveMcpAvailability(connector.installed, cs);
                // Preset card chrome is enterprise-only (personal never receives mcp_template cards).
                const isPreset = enterpriseEdition && isPresetConnectorSource(connector.source);
                const conflicted = enterpriseEdition && connector.conflictWithPreset === true;
                return (
                  <MyMarketCard
                    key={connector.id}
                    title={connector.displayName}
                    tags={
                      isPreset
                        ? [t('connectorMarket.filters.preset')]
                        : conflicted
                          ? [t('connectorMarket.presetConflict.tag')]
                          : undefined
                    }
                    description={
                      conflicted
                        ? t('connectorMarket.presetConflict.notice')
                        : (connector.description ?? '')
                    }
                    iconUrl={connector.icon ?? undefined}
                    state={isPreset ? 'connected' : cs}
                    busyKind={busyMap[connector.id] ?? busyMap[connector.runtimePackageName]}
                    onOpenDetail={
                      activateCard(connector.id, () => onOpenConnectorDetail(connector.id))
                    }
                    canOpenDetail={selectionMode || mcpInstalled || isPreset}
                    selection={selectionMode ? {
                      selected: selectedIds.has(connector.id),
                      disabled: batchRunning || conflicted || !selectableIds.has(connector.id),
                      onToggle: () => toggleSelected(connector.id),
                    } : undefined}
                    onUse={
                      conflicted
                        ? undefined
                        : onUse
                          ? () => onUse?.({ kind: 'mcp', id: connector.runtimePackageName })
                          : undefined
                    }
                    onQuickInstall={
                      // Conflicted leftovers stay uninstallable from detail, but
                      // must not fall through to MarketCard's idle/error connect button.
                      isPreset || conflicted || cs === 'connected'
                        ? undefined
                        : () => handleConnectorQuickAdd(connector.id)
                    }
                    quickAction={mcpInstalled ? 'connect' : 'install'}
                    hideConnectedAction={isPreset || conflicted ? !onUse : undefined}
                    onCancelConnect={
                      isPreset
                        ? undefined
                        : () => void cancelConnectAction(connector.runtimePackageName)
                    }
                  />
                );
              })
            : visibleMyPlugins.map((entry) => {
                if (entry.kind === 'system') {
                  const pkg = entry.pkg;
                  return (
                    <MyMarketCard
                      key={`system-${pkg.id}`}
                      title={localizedText(pkg.displayName, i18n.language)}
                      tags={systemPluginTags(pkg)}
                      description={localizedText(pkg.displayDescription, i18n.language)}
                      iconUrl={pkg.avatar || undefined}
                      state={systemInstallingIds[pkg.id] ? 'connecting' : pkg.installed ? 'connected' : 'idle'}
                      busyKind="install"
                      actionDisabled={!!systemBusyIds[pkg.id]}
                      onOpenDetail={activateCard(systemSelectId(pkg), () => onOpenSystemPluginDetail(pkg.id))}
                      selection={selectionMode ? {
                        selected: selectedIds.has(systemSelectId(pkg)),
                        disabled: batchRunning || !selectableIds.has(systemSelectId(pkg)),
                        onToggle: () => toggleSelected(systemSelectId(pkg)),
                      } : undefined}
                      headerAction={selectionMode ? undefined : systemPluginHeaderAction(pkg)}
                      hideConnectedAction
                      onQuickInstall={() => { void installSystemPlugin(pkg.id); }}
                      quickAction="install"
                    />
                  );
                }
                const pkg = entry.pkg;
                const pluginInstalled = !!installed[pkg.id];
                const pluginConnected = (pluginConnectionStateMap[pkg.id] ?? 'disconnected') === 'connected';
                const tags = Array.from(new Set([
                  t('connectorMarket.tabs.agentPlugin'),
                  ...(pkg.tags ?? []).map((tag) => localizedText(tag, i18n.language)),
                ]));
                return (
                  <MyMarketCard
                    key={`agent-${pkg.id}`}
                    title={localizedText(pkg.displayName, i18n.language)}
                    tags={tags}
                    description={localizedText(pkg.displayDescription, i18n.language)}
                    iconUrl={pkg.avatar || undefined}
                    state={pluginInstallingIds[pkg.id] ? 'connecting' : pluginInstalled ? 'connected' : 'idle'}
                    busyKind="install"
                    actionMode="use"
                    actionDisabled={!!pluginInstallingIds[pkg.id]}
                    onOpenDetail={activateCard(pkg.id, () => onOpenPluginDetail(pkg.id))}
                    selection={selectionMode ? {
                      selected: selectedIds.has(pkg.id),
                      disabled: batchRunning || !selectableIds.has(pkg.id),
                      onToggle: () => toggleSelected(pkg.id),
                    } : undefined}
                    onUse={onUse ? () => (pluginConnected ? onUse({ kind: 'plugin', id: pkg.runtimePackageName }) : onOpenPluginDetail(pkg.id)) : undefined}
                    // 触发条件要跟着卡片态走，不能只看 installed——"已安装但 MCP 未连接"这个
                    // 组合下 derivePluginCardState 也会算出 'idle'（见该函数注释），"+"按钮同样
                    // 要能点（点击后重新触发安装，对应按钮矩阵"已安装+未连接：+号"这一格）。
                    onQuickInstall={
                      derivePluginCardState(pluginInstalled, pluginConnected) === 'connected'
                        ? undefined
                        : () => installPlugin(pkg.id)
                    }
                  />
                );
              })
          : topTab === 'mcp'
            ? visibleConnectors.map((connector) => {
                const cs = mcpCardStates[connector.runtimePackageName];
                const { installed: mcpInstalled } = deriveMcpAvailability(connector.installed, cs);
                return (
                  <MarketCard
                    key={connector.id}
                    title={connector.displayName}
                    description={connector.description ?? ''}
                    iconUrl={connector.icon ?? undefined}
                    state={cs}
                    busyKind={busyMap[connector.id] ?? busyMap[connector.runtimePackageName]}
                    canOpenDetail
                    onOpenDetail={
                      activateCard(connector.id, () => onOpenConnectorDetail(connector.id))
                    }
                    selection={selectionMode ? {
                      selected: selectedIds.has(connector.id),
                      disabled: batchRunning || !selectableIds.has(connector.id),
                      onToggle: () => toggleSelected(connector.id),
                    } : undefined}
                    onQuickAdd={() => {
                      if (connector.hasUpdate) {
                        handleConnectorUpdatePlaceholder();
                        return;
                      }
                      void handleConnectorQuickAdd(connector.id);
                    }}
                    quickAction={
                      connector.hasUpdate ? 'update' : mcpInstalled ? 'connect' : 'install'
                    }
                    onCancelConnect={() => void cancelConnectAction(connector.runtimePackageName)}
                    onUse={onUse ? () => onUse({ kind: 'mcp', id: connector.runtimePackageName }) : undefined}
                  />
                );
              })
            : pluginKind === 'system'
              ? visibleSystemPlugins.map((pkg) => (
                <MarketCard
                  key={pkg.id}
                  title={localizedText(pkg.displayName, i18n.language)}
                  tags={systemPluginTags(pkg)}
                  description={localizedText(pkg.displayDescription, i18n.language)}
                  iconUrl={pkg.avatar || undefined}
                  // 与 agent 插件卡片一致：安装中显示“安装中…”加载态，而不是仅禁用按钮。
                  state={
                    systemInstallingIds[pkg.id] || checkingSystemInstallId === pkg.id
                      ? 'connecting'
                      : pkg.installed ? 'connected' : 'idle'
                  }
                  busyKind="install"
                  actionDisabled={
                    !!systemBusyIds[pkg.id]
                    || checkingSystemInstallId === pkg.id
                    || pendingSystemInstallId === pkg.id
                  }
                  canOpenDetail
                  onOpenDetail={() => onOpenSystemPluginDetail(pkg.id)}
                  onQuickAdd={() => {
                    void requestSystemPluginInstall(pkg.id, pkg.packageId || pkg.id);
                  }}
                  headerAction={systemPluginHeaderAction(pkg)}
                  hideConnectedAction
                />
              ))
            : visiblePlugins.map((pkg) => {
                const pluginInstalled = !!installed[pkg.id];
                const pluginConnected = (pluginConnectionStateMap[pkg.id] ?? 'disconnected') === 'connected';
                return (
                  <MarketCard
                    key={pkg.id}
                    title={localizedText(pkg.displayName, i18n.language)}
                    tags={(pkg.tags ?? []).map(tag => localizedText(tag, i18n.language))}
                    description={localizedText(pkg.displayDescription, i18n.language)}
                    iconUrl={pkg.avatar || undefined}
                    state={pluginInstallingIds[pkg.id] ? 'connecting' : pluginInstalled ? 'connected' : 'idle'}
                    busyKind="install"
                    actionDisabled={!!pluginInstallingIds[pkg.id]}
                    canOpenDetail
                    onOpenDetail={activateCard(pkg.id, () => onOpenPluginDetail(pkg.id))}
                    selection={selectionMode ? {
                      selected: selectedIds.has(pkg.id),
                      disabled: batchRunning || !selectableIds.has(pkg.id),
                      onToggle: () => toggleSelected(pkg.id),
                    } : undefined}
                    onUse={onUse ? () => (pluginConnected ? onUse({ kind: 'plugin', id: pkg.runtimePackageName }) : onOpenPluginDetail(pkg.id)) : undefined}
                    // 同款修正：不能只看 installed，见上面"我的插件"卡片同名 prop 的注释。
                    // Marketplace installation can resume pending connector setup.
                    onQuickAdd={() => {
                      if (derivePluginCardState(pluginInstalled, pluginConnected) !== 'connected')
                        installPlugin(pkg.id);
                    }}
                  />
                );
              })}
        {isEmpty && (
          <EmptyState
            id="connector-market-empty"
            className="col-span-full"
            text={
                enterpriseMcpPlaza
                  ? enterprisePlazaWaiting
                    ? t('connectorMarket.empty.loadingMcp')
                    : enterprisePlazaFailed
                      ? t('connectorMarket.empty.sourceUnavailable')
                      : t('connectorMarket.empty.searchNoResult')
                  : activeIsLoading
                    ? t(
                        topTab === 'my'
                          ? myKind === 'mcp'
                            ? 'connectorMarket.empty.loadingMyMcp'
                            : 'connectorMarket.empty.loadingMyPlugin'
                          : topTab === 'mcp'
                            ? 'connectorMarket.empty.loadingMcp'
                            : 'connectorMarket.empty.loadingPlugin',
                      )
                    : topTab === 'my'
                      ? t(myKind === 'mcp' ? 'connectorMarket.empty.myMcp' : 'connectorMarket.empty.myPlugin')
                      : t('connectorMarket.empty.searchNoResult')}
          >
            {enterprisePlazaFailed ? (
              <button
                type="button"
                onClick={retryEnterprisePlaza}
                data-testid="connector-market-empty-retry"
                className="h-8 rounded-[16px] border border-border px-3 text-xs text-text hover:bg-secondary/40"
              >
                {t('common.retry')}
              </button>
            ) : null}
          </EmptyState>
        )}
        {hasMoreMarketItems ? (
          <div
            ref={marketSentinelRef}
            className="flex items-center justify-center gap-2 py-4"
            role="status"
            aria-label={t('connectorMarket.loadMore')}
            data-testid="connector-market-load-more"
          >
            <LoadingSpinner size={16} testId="connector-market-load-more-spinner" />
            <span className="text-sm text-text-muted">{t('connectorMarket.loadMore')}</span>
          </div>
        ) : null}
        </div>
      </div>

      {selectionMode && (
        <div
          className="pointer-events-none absolute inset-x-0 bottom-4 z-20 flex justify-center"
          data-testid="connector-market-batch-bar"
        >
          <div className="pointer-events-auto flex items-center gap-2 rounded-[20px] border border-border bg-popover px-4 py-2 shadow-lg">
            {batchRunning ? (
              <span
                className="flex items-center gap-1.5 text-xs text-text-muted"
                data-testid="connector-market-batch-processing"
              >
                <LoadingSpinner size={14} testId="connector-market-batch-spinner" />
                {t('connectorMarket.batch.processing')}
              </span>
            ) : (
              <span className="text-xs text-text-muted" data-testid="connector-market-batch-count">
                {t('connectorMarket.batch.selected', { count: selectedIds.size })}
              </span>
            )}
            <button
              type="button"
              disabled={batchRunning}
              onClick={toggleSelectAll}
              aria-pressed={allSelectableSelected}
              data-testid="connector-market-batch-select-all"
              data-variant={allSelectableSelected ? 'clear' : 'all'}
              className="h-8 rounded-[16px] px-3 text-xs text-text-muted hover:bg-secondary/40 hover:text-text disabled:opacity-50"
            >
              {t(allSelectableSelected ? 'connectorMarket.batch.clearAll' : 'connectorMarket.batch.selectAll')}
            </button>
            {hasTogglableSelection && (
              <>
                <button
                  type="button"
                  disabled={batchRunning || !selectedIds.size}
                  onClick={() => setBatchAction('enable')}
                  data-testid="connector-market-batch-enable"
                  className="h-8 rounded-[16px] border border-border px-3 text-xs text-text hover:bg-secondary/40 disabled:opacity-50"
                >
                  {t(myKind === 'mcp' ? 'connectorMarket.batch.connect' : 'connectorMarket.batch.enable')}
                </button>
                <button
                  type="button"
                  disabled={batchRunning || !selectedIds.size}
                  onClick={() => setBatchAction('disable')}
                  data-testid="connector-market-batch-disable"
                  className="h-8 rounded-[16px] border border-border px-3 text-xs text-text hover:bg-secondary/40 disabled:opacity-50"
                >
                  {t(myKind === 'mcp' ? 'connectorMarket.batch.disconnect' : 'connectorMarket.batch.disable')}
                </button>
              </>
            )}
            <button
              type="button"
              disabled={batchRunning || !selectedIds.size}
              onClick={() => setBatchAction('delete')}
              data-testid="connector-market-batch-delete"
              className="h-8 rounded-[16px] bg-danger px-4 text-xs text-text-inverse disabled:opacity-50"
            >
              {t(myKind === 'plugin' && pluginKind === 'system'
                ? 'connectorMarket.batch.uninstall'
                : 'connectorMarket.batch.delete')}
            </button>
            <button
              type="button"
              disabled={batchRunning}
              onClick={exitSelectionMode}
              data-testid="connector-market-batch-cancel"
              className="h-8 rounded-[16px] px-3 text-xs text-text-muted hover:bg-secondary/40 hover:text-text disabled:opacity-50"
            >
              {t('connectorMarket.common.cancel')}
            </button>
          </div>
        </div>
      )}

      {batchAction && batchConfirm && (
        <ConfirmDialog
          title={batchConfirm.title}
          message={batchConfirm.message}
          confirmLabel={batchConfirm.confirmLabel}
          onCancel={() => setBatchAction(null)}
          onConfirm={() => {
            void handleBatchAction(batchAction);
          }}
        />
      )}

      {batchResultDialog && (
        <BatchResultDialog
          {...batchResultDialog}
          onClose={() => setBatchFailureDialog(null)}
        />
      )}

      {tokenTarget && (
        <ConnectTokenModal
          name={tokenTarget.name}
          displayName={tokenTarget.displayName}
          iconUrl={tokenTarget.icon}
          response={tokenTarget.response}
          onCancel={() => setTokenTarget(null)}
          onConnected={() => setTokenTarget(null)}
        />
      )}

      {authTarget && (
        <CliAuthModal
          name={authTarget.name}
          initial={authTarget.response}
          onCancel={() => setAuthTarget(null)}
          onConnected={() => setAuthTarget(null)}
        />
      )}

      {pendingSystemInstallId && (
        <ConfirmDialog
          title={t('connectorMarket.systemPlugin.multiEnableTitle')}
          message={t('connectorMarket.systemPlugin.multiEnableMessage')}
          confirmLabel={t('connectorMarket.systemPlugin.multiEnableConfirm')}
          onCancel={() => setPendingSystemInstallId(null)}
          onConfirm={() => {
            const installId = pendingSystemInstallId;
            setPendingSystemInstallId(null);
            void installSystemPlugin(installId);
          }}
        />
      )}

      <PendingConnectorModals flow={pluginInstallFlow} />
    </div>
  );
}

function buildCategoryTabs(
  facets: Array<{ category: string; count: number }>,
  allLabel: string,
  otherLabel: string,
  labelFor: (category: string) => string,
): Array<{ value: string; label: string }> {
  const named = facets.filter((entry) => entry.category);
  const tabs = [{ value: 'all', label: allLabel }];
  for (const entry of named) tabs.push({ value: entry.category, label: labelFor(entry.category) });
  if (facets.some((entry) => !entry.category)) tabs.push({ value: 'other', label: otherLabel });
  return tabs;
}

function MenuItem({ label, onClick }: { label: string; onClick: () => void }) {
  return (
    <button type="button" role="menuitem" onClick={onClick} className="dropdown-menu-item">
      {label}
    </button>
  );
}
