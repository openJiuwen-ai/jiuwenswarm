import { matchesAssetName } from '../../features/assetNameSearch';
import { InstallationFilterSelect, matchesInstallation, type InstallationFilter } from '../marketplace/InstallationFilterSelect';
import { MineSourceFilterSelect, matchesMineSource, type MineSourceFilter } from '../marketplace/MineSourceFilterSelect';
import { catalogCacheOf } from '../../features/catalogCache';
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
import { useConnectorStore } from '../../stores/connectorStore';
import { usePluginPackageStore } from '../../stores/pluginPackageStore';
import { useSystemPluginStore } from '../../stores/systemPluginStore';
import { localizedText } from '../../types/localized';
import type { SystemPluginSummary } from '../../types/systemPlugin';
import { connectorApi, type ConnectorSourceProvider } from '../../services/connectorApi';
import { pluginPackagesApi } from '../../services/pluginPackagesApi';
import type { PluginPackageSummary } from '../../types/pluginPackage';
import { MarketCard } from './MarketCard';
import { MyMarketCard } from './MyMarketCard';
import { SystemPluginSwitch } from './SystemPluginSwitch';
import { ConfirmDialog } from './ConfirmDialog';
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
  SUITE_CATEGORY,
  type SuiteId,
  type SuiteStatus,
  type Suites,
} from '../../features/officeAddins/officeAddins';
import { toast } from '../ui/Toast/toastStore';

export type MarketKind = 'plugin' | 'mcp';
// 应用市场（原 'app' tab）已提升为侧边栏一级入口（AppMarketPage），扩展页不再承载。
export type PluginKind = 'agent' | 'system';
export type TopTab = MarketKind | 'my';

// Hub 搜索失败 toast 用独立 id，不与 CONNECTOR_ERROR_TOAST_ID 共用：
// 搜索失败是随查询瞬态出现的信号，不应顶掉页壳/抽屉的系统级错误提示
// （那几处保持共享 id 的"同类收敛"设计不变）。
const HUB_SEARCH_ERROR_TOAST_ID = 'connector-market-hub-search-error';

type MyPluginEntry =
  | { kind: 'agent'; pkg: PluginPackageSummary }
  | { kind: 'system'; pkg: SystemPluginSummary };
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
  onCreateWithUpload: () => void;
  onRegisterCustomMcp: () => void;
  /** 主动刷新当前列表；Hub 目录走后端后台刷新，不阻塞 UI。 */
  onRefresh: () => Promise<void>;
  /** 点击刷新时递增，用于重跑带搜索词的直连查询。 */
  refreshNonce: number;
  /** Enterprise multi-source catalogue tabs (D-08). Personal edition leaves empty. */
  connectorSources?: ConnectorSourceProvider[];
  selectedConnectorSourceId?: string;
  onConnectorSourceChange?: (sourceId: string) => void;
}

// MCP 分类是后端下发的自由字符串；按当前已加载的连接器统计前 N 个分类，其余归入“其他”。
const CATEGORY_TOP_N = 6;

/** 首批渲染数量；触底后每批追加同数量（列表数据在内存中，这里做增量展示）。 */
const MARKET_BATCH_SIZE = 30;
/** 触底判定余量：距滚动底部不足该像素即视为到底。 */
const LOAD_MORE_THRESHOLD_PX = 40;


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
  connectorSources = [],
  selectedConnectorSourceId = '',
  onConnectorSourceChange,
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
  const [marketConnectorResults, setMarketConnectorResults] = useState<ConnectorSummary[] | null>(null);
  const [marketPluginResults, setMarketPluginResults] = useState<PluginPackageSummary[] | null>(null);
  const [marketSearchLoading, setMarketSearchLoading] = useState(false);
  const marketSearchRevisionRef = useRef(0);
  const [createMenuOpen, setCreateMenuOpen] = useState(false);
  const [refreshing, setRefreshing] = useState(false);
  const [checkingSystemInstallId, setCheckingSystemInstallId] = useState<string | null>(null);
  const [pendingSystemInstallId, setPendingSystemInstallId] = useState<string | null>(null);
  const createMenuRef = useRef<HTMLDivElement>(null);
  useClickOutside(createMenuRef, () => setCreateMenuOpen(false));
  const scrollRef = useRef<HTMLDivElement>(null);
  const marketSentinelRef = useRef<HTMLDivElement | null>(null);
  const [marketVisibleCount, setMarketVisibleCount] = useState(MARKET_BATCH_SIZE);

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

  // packages/localPackages：现在跟 MCP 侧一样由后端 filter 参数分好（builtin/local，见
  // ConnectorMarket/index.tsx 的 load() 和 pluginPackageStore.ts 头注释），"插件广场"用
  // packages（filter='builtin'），"我的插件"用 localPackages（filter='local'）——之前"插件广场"
  // 传 undefined 拿混合列表、靠前端 pkg.source 二次过滤是遗留写法，2026-08-19 对齐 MCP 侧改掉。
  const packages = usePluginPackageStore((s) => s.packages);
  const localPackages = usePluginPackageStore((s) => s.localPackages);
  const [installationFilter, setInstallationFilter] = useState<InstallationFilter>('all');
  const [mineSourceFilter, setMineSourceFilter] = useState<MineSourceFilter>('all');
  // Enterprise mine list mixes preset / custom / hub — source filter only there.
  // Personal keeps the original installation filter UI and behavior.
  const useMineSourceFilter = enterpriseEdition && topTab === 'my' && myKind === 'mcp';
  const pluginInstallingIds = usePluginPackageStore(s => s.installingIds);
  const installed = usePluginPackageStore((s) => s.installed);
  const pluginConnectionStateMap = usePluginPackageStore((s) => s.connectionStateMap);
  const installPlugin = usePluginPackageStore((s) => s.install);
  const pluginIsLoading = usePluginPackageStore((s) => s.isLoading);
  const pluginInstallPendingMap = usePluginPackageStore((s) => s.installPendingMap);
  const clearPluginInstallPending = usePluginPackageStore((s) => s.clearInstallPending);

  const systemCatalog = useSystemPluginStore((s) => s.catalog);
  const systemMine = useSystemPluginStore((s) => s.mine);
  const systemBusyIds = useSystemPluginStore((s) => s.busyIds);
  const systemInstallingIds = useSystemPluginStore((s) => s.installingIds);
  const systemLoading = useSystemPluginStore((s) => s.loading);
  const installSystemPlugin = useSystemPluginStore((s) => s.install);
  const setSystemPluginEnabled = useSystemPluginStore((s) => s.setEnabled);

  const systemPluginHeaderAction = (pkg: SystemPluginSummary) => {
    if (!pkg.installed) return undefined;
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

  useEffect(() => {
    const searchQuery = query.trim();
    const isMarketplace = topTab === 'mcp' || (topTab === 'plugin' && pluginKind === 'agent');
    const revision = ++marketSearchRevisionRef.current;
    if (!isMarketplace || !searchQuery) {
      setMarketConnectorResults(null);
      setMarketPluginResults(null);
      setMarketSearchLoading(false);
      return;
    }
    // Enterprise MCP catalogue requires source_id (skills-source alignment).
    if (topTab === 'mcp' && connectorSources.length > 0 && !selectedConnectorSourceId) {
      setMarketConnectorResults(null);
      setMarketSearchLoading(false);
      return;
    }

    setMarketSearchLoading(true);
    const timer = window.setTimeout(() => {
      const search = topTab === 'mcp'
        ? connectorApi.list(equipmentListFilter('mcp', 'catalog'), searchQuery, {
            sourceId: selectedConnectorSourceId || undefined,
          })
        : pluginPackagesApi.list('builtin+hub', searchQuery);
      void search
        .then((items) => {
          if (revision !== marketSearchRevisionRef.current) return;
          if (topTab === 'mcp') {
            const connectors = items as ConnectorSummary[];
            setMarketConnectorResults(connectors);
            // Keep detail-page lookup working for search hits (not only builtinConnectors).
            useConnectorStore.getState().rememberConnectors(connectors);
          } else setMarketPluginResults(items as PluginPackageSummary[]);
        })
        .catch((error) => {
          if (revision !== marketSearchRevisionRef.current) return;
          if (topTab === 'mcp') setMarketConnectorResults([]);
          else setMarketPluginResults([]);
          // Hub 目录拉取失败不能静默吞成空结果（与"真的没搜到"无法区分）；
          // 后端 mcp.list 已把失败按 ok=false 上报，这里弹出可重试的提示。
          if (topTab === 'mcp') {
            const message = error instanceof Error ? error.message : '';
            toast.open({
              id: HUB_SEARCH_ERROR_TOAST_ID,
              content: message
                ? `${t('connectorMarket.errors.hubSearchFailed')}: ${message}`
                : t('connectorMarket.errors.hubSearchFailed'),
              variant: 'error',
              duration: 5,
              testId: 'connector-market-toast',
              dataVariant: 'error',
            });
          }
        })
        .finally(() => {
          if (revision === marketSearchRevisionRef.current) setMarketSearchLoading(false);
        });
    }, 500);
    return () => window.clearTimeout(timer);
  }, [query, topTab, pluginKind, refreshNonce, selectedConnectorSourceId, connectorSources.length]);

  const handleRefreshClick = async () => {
    if (refreshing) return;
    setRefreshing(true);
    try {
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
      clearPluginInstallPending(id);
      void installPlugin(id);
    },
    () => {
      // 依赖 connector 自动连接失败/被取消：清掉这条 pending 记录。不清的话下面这个 effect 会
      // 立刻再匹配到它、又 start() 一遍——尤其是以前 deps 里带着 pluginInstallFlow.active 时，
      // flow 一结束 active 变 false 就重新触发，直接死循环狂打 mcp.connect（2026-08-31 修）。
      const id = pendingInstallIdRef.current;
      pendingInstallIdRef.current = null;
      if (id) clearPluginInstallPending(id);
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

  // 分类 tab 只在"MCP广场"用，统计源直接是 builtinConnectors（filter=builtin 的结果，恒为
  // built_in），不再需要按 source 过滤——后端已经按 filter 分好了。
  const mcpTopCategories = useMemo(() => {
    const counts = new Map<string, number>();
    for (const connector of builtinConnectors) {
      const cat = connector.category.trim();
      if (!cat) continue;
      counts.set(cat, (counts.get(cat) ?? 0) + 1);
    }
    return [...counts.entries()]
      .sort((a, b) => b[1] - a[1])
      .map(([key]) => key)
      .slice(0, CATEGORY_TOP_N);
  }, [builtinConnectors]);

  const mcpTopCategorySet = useMemo(() => new Set(mcpTopCategories), [mcpTopCategories]);

  const categoryTabs = useMemo(() => {
    const hasOther = builtinConnectors.some((connector) => !mcpTopCategorySet.has(connector.category.trim()));
    const tabs = [
      { value: 'all', label: t('connectorMarket.categories.all') },
      ...mcpTopCategories.map((key) => ({ value: key, label: t(`connectorMarket.categories.${key}`, key) })),
    ];
    if (hasOther) tabs.push({ value: 'other', label: t('connectorMarket.categories.other') });
    return tabs;
  }, [builtinConnectors, mcpTopCategories, mcpTopCategorySet, t]);

  const pluginTopCategories = useMemo(() => {
    const counts = new Map<string, number>();
    for (const pkg of packages) {
      const cat = pkg.category.trim();
      if (!cat) continue;
      counts.set(cat, (counts.get(cat) ?? 0) + 1);
    }
    return [...counts.entries()]
      .sort((a, b) => b[1] - a[1])
      .map(([key]) => key)
      .slice(0, CATEGORY_TOP_N);
  }, [packages]);

  const pluginTopCategorySet = useMemo(() => new Set(pluginTopCategories), [pluginTopCategories]);

  const pluginCategoryTabs = useMemo(() => {
    const hasOther = packages.some((pkg) => !pluginTopCategorySet.has(pkg.category.trim()));
    const tabs = [
      { value: 'all', label: t('connectorMarket.categories.all') },
      ...pluginTopCategories.map((key) => ({ value: key, label: t(`connectorMarket.categories.${key}`, key) })),
    ];
    if (hasOther) tabs.push({ value: 'other', label: t('connectorMarket.categories.other') });
    return tabs;
  }, [packages, pluginTopCategories, pluginTopCategorySet, t]);

  const filteredConnectors = useMemo(() => {
    if (topTab === 'my' ? myKind !== 'mcp' : topTab !== 'mcp') return [];
    const q = query.trim().toLowerCase();
    // "我的MCP"vs"MCP广场"现在由后端 filter 参数分好（builtin/local，见 connectorStore.ts
    // 头注释），前端不用再按 source 二次过滤——2026-08-17 用户已确认按 MCP 接口文档 v2 实现，
    // 2026-08-10"我的 vs 广场只看 source、与连接状态无关"的旧结论作废：一个已连接的预置 MCP
    // 现在会同时出现在两个 tab 里。分类筛选（category）只在"广场"视角适用，"我的"没有分类 tab。
    const base = topTab === 'my'
      ? myConnectors
      : q
        ? marketConnectorResults ?? []
        : builtinConnectors;
    return base.filter((connector) => {
      if (useMineSourceFilter) {
        if (!matchesMineSource(connector.source, mineSourceFilter)) return false;
      } else if (!matchesInstallation(connector.installed, installationFilter)) {
        return false;
      }
      if (topTab !== 'my' && category !== 'all') {
        const cat = connector.category.trim();
        if (category === 'other' ? mcpTopCategorySet.has(cat) : cat !== category) return false;
      }

      if (topTab === 'my' && q && !matchesAssetName(query, [connector.displayName])) return false;
      return true;
    });
  }, [
    builtinConnectors,
    myConnectors,
    topTab,
    myKind,
    category,
    mcpTopCategorySet,
    query,
    installationFilter,
    mineSourceFilter,
    useMineSourceFilter,
    marketConnectorResults,
  ]);

  const filteredPlugins = useMemo(() => {
    if (topTab === 'my' ? myKind !== 'plugin' : topTab !== 'plugin') return [];
    if (topTab === 'plugin' && pluginKind !== 'agent') return [];
    const q = query.trim().toLowerCase();
    // “我的插件”vs“插件广场”由后端 filter 参数分好，前端不再按 pkg.source 二次过滤。
    const base = topTab === 'my'
      ? localPackages
      : q
        ? marketPluginResults ?? []
        : packages;
    return base.filter((pkg) => {
      if (!matchesInstallation(!!installed[pkg.id], installationFilter)) return false;
      if (topTab !== 'my' && pluginCategory !== 'all') {
        const cat = pkg.category.trim();
        if (pluginCategory === 'other' ? pluginTopCategorySet.has(cat) : cat !== pluginCategory) return false;
      }

      if (topTab === 'my' && !matchesAssetName(query, [localizedText(pkg.displayName, i18n.language)])) return false;
      return true;
    });
  }, [
    installationFilter,
    packages,
    localPackages,
    topTab,
    myKind,
    pluginKind,
    pluginCategory,
    pluginTopCategorySet,
    installed,
    query,
    marketPluginResults,
    i18n.language,
  ]);

  // 桌面端 Office 加载项套件：状态接口每列出一个套件就出一张本地卡片，置顶，不依赖 Hub。
  // 不是插件包（安装发生在本机系统和 Office 里，不在 agent 服务端），但跟插件卡片走同一套
  // 搜索/安装状态/分类筛选；已安装的同时出现在"我的扩展 / 插件"里。
  const officeCards = useMemo(() => {
    if (!officeSuites || (topTab === 'my' ? myKind !== 'plugin' : topTab !== 'plugin')) return [];
    if (topTab === 'plugin' && pluginKind !== 'agent') return [];
    return (Object.entries(officeSuites) as [SuiteId, SuiteStatus][]).filter(([suite, status]) => {
      if (topTab === 'my' && !status.installed) return false;
      if (!matchesInstallation(status.installed, installationFilter)) return false;
      if (topTab !== 'my' && pluginCategory !== 'all') {
        if (pluginCategory === 'other' ? pluginTopCategorySet.has(SUITE_CATEGORY) : SUITE_CATEGORY !== pluginCategory) {
          return false;
        }
      }
      return matchesAssetName(query, [t(`officeAddins.suites.${suite}.title`), t(`officeAddins.suites.${suite}.what`)]);
    });
  }, [officeSuites, topTab, myKind, pluginKind, installationFilter, pluginCategory, pluginTopCategorySet, query, t]);

  const filteredSystemPlugins = useMemo(() => {
    const inPluginTab = topTab === 'plugin' && pluginKind === 'system';
    const inMyTab = topTab === 'my' && myKind === 'plugin';
    if (!inPluginTab && !inMyTab) return [];
    const base = topTab === 'my' ? systemMine : systemCatalog;
    return base.filter((pkg) => {
      if (!matchesInstallation(pkg.installed, installationFilter)) return false;
      if (query.trim() && !matchesAssetName(query, [localizedText(pkg.displayName, i18n.language)])) return false;
      return true;
    });
  }, [pluginKind, topTab, myKind, systemCatalog, systemMine, installationFilter, query, i18n.language]);

  const filteredMyPlugins = useMemo<MyPluginEntry[]>(() => {
    if (topTab !== 'my' || myKind !== 'plugin') return [];
    return [
      ...filteredPlugins.map((pkg) => ({ kind: 'agent' as const, pkg })),
      ...filteredSystemPlugins.map((pkg) => ({ kind: 'system' as const, pkg })),
    ];
  }, [topTab, myKind, filteredPlugins, filteredSystemPlugins]);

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
  // 列表为空时要分清"数据还没回来"和"回来了但真的没有"——首次/切 tab 的非静默 loadList() 会把
  // 对应 store 的 isLoading 短暂置 true，10s 静默轮询不影响它（见两个 store 的 loadList 实现），
  // 用它区分空态文案该显示"加载中"还是"没有找到匹配的结果"。
  const activeIsLoading = (topTab === 'mcp' || (topTab === 'plugin' && pluginKind === 'agent')) && query.trim()
    ? marketSearchLoading
    : activeKindForEmpty === 'mcp'
      ? connectorIsLoading
      : topTab === 'my' && myKind === 'plugin'
        ? pluginIsLoading || systemLoading
        : pluginKind === 'system'
          ? systemLoading
          : pluginIsLoading;

  // 切换 tab/子筛选/分类/状态筛选/搜索词都会让 activeList 变成一份新列表，统一回到首批
  //（对齐原分页的重置行为，同款处理见 CronPanel/index.tsx 的"搜索内容变化时重置回第 1 页"）。
  useEffect(() => {
    setMarketVisibleCount(MARKET_BATCH_SIZE);
  }, [topTab, myKind, pluginKind, category, pluginCategory, query, installationFilter, mineSourceFilter]);

  const hasMoreMarketItems = marketVisibleCount < activeList.length;
  const visibleConnectors = filteredConnectors.slice(0, marketVisibleCount);
  const visiblePlugins = filteredPlugins.slice(0, marketVisibleCount);
  const visibleSystemPlugins = filteredSystemPlugins.slice(0, marketVisibleCount);
  const visibleMyPlugins = filteredMyPlugins.slice(0, marketVisibleCount);

  const appendNextMarketBatch = useCallback(() => {
    setMarketVisibleCount((count) => Math.min(count + MARKET_BATCH_SIZE, activeList.length));
  }, [activeList.length]);

  // 时间戳节流：滚动/IntersectionObserver 高频触发，100ms 内只允许追加一次
  //（三层机制对齐 CatalogPage/GroupCatalogPage/PickerListRegion）。
  const lastAppendAtRef = useRef(0);
  const tryAppendMarketBatch = useCallback(() => {
    const now = performance.now();
    if (now - lastAppendAtRef.current < 100) return;
    lastAppendAtRef.current = now;
    appendNextMarketBatch();
  }, [appendNextMarketBatch]);

  // 第 2 层滚动触底兜底（IntersectionObserver 为主路径）：快速滑动越过哨兵时覆盖。
  const handleListScroll = useCallback(() => {
    const el = scrollRef.current;
    if (!el || !hasMoreMarketItems) return;
    if (el.scrollTop + el.clientHeight >= el.scrollHeight - LOAD_MORE_THRESHOLD_PX) tryAppendMarketBatch();
  }, [hasMoreMarketItems, tryAppendMarketBatch]);

  // 第 1 层主路径：底部加载组件（哨兵）进入视口即追加下一批；rootMargin 提前
  // LOAD_MORE_THRESHOLD_PX 触发。jsdom 等无布局环境没有 IntersectionObserver，
  // 跳过（由 onScroll + 兜底 effect 覆盖）。hasMore 翻转时哨兵会卸载/重挂，
  // 依赖带上它让 observer 重新挂到新节点。
  useEffect(() => {
    if (typeof IntersectionObserver === 'undefined') return;
    const root = scrollRef.current;
    const sentinel = marketSentinelRef.current;
    if (!root || !sentinel) return;
    const observer = new IntersectionObserver(
      (entries) => {
        if (entries.some((entry) => entry.isIntersecting)) tryAppendMarketBatch();
      },
      { root, rootMargin: `0px 0px ${LOAD_MORE_THRESHOLD_PX}px 0px` },
    );
    observer.observe(sentinel);
    return () => observer.disconnect();
  }, [hasMoreMarketItems, tryAppendMarketBatch]);

  // 第 3 层兜底：首批没撑出滚动条（大屏/卡片较小）时 onScroll 永不触发、哨兵恒在
  // 视口内但 IntersectionObserver 不会再回调（已处于相交态），这里持续追加直到
  // 出现滚动条或加载完。clientHeight === 0（无布局，如 jsdom）时跳过，避免误判。
  useEffect(() => {
    const el = scrollRef.current;
    if (!el || !hasMoreMarketItems) return;
    if (el.clientHeight === 0 || el.scrollHeight > el.clientHeight) return;
    appendNextMarketBatch();
  }, [hasMoreMarketItems, appendNextMarketBatch, marketVisibleCount]);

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
            {useMineSourceFilter ? (
              <MineSourceFilterSelect value={mineSourceFilter} onChange={setMineSourceFilter} />
            ) : (
              <InstallationFilterSelect value={installationFilter} onChange={setInstallationFilter} />
            )}
            <PageToolbarSearch
              wrapperTestId="connector-market-search"
              inputTestId="connector-market-search-input"
              value={query}
              onChange={(event) => setQuery(event.target.value)}
              onClear={() => setQuery('')}
              placeholder={topTab === 'my' ? t('common.searchName') : t(`connectorMarket.search.${topTab}`)}
            />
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
                      <MenuItem
                        label={t('connectorMarket.create.registerMcp')}
                        onClick={() => {
                          setCreateMenuOpen(false);
                          onRegisterCustomMcp();
                        }}
                      />
                    )}
                  </div>
                )}
              </div>
            )}
          </div>
        </div>
      </div>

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

      {/* 2026-08-29 MCP 广场目前都不带 tag（category 多为空），分类 tab 行先隐藏——去掉 false 即恢复 */}
      {false && topTab === 'mcp' && categoryTabs.length > 1 && (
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

      {/* 我的扩展：企业版只保留连接器；个人版保留插件 + 连接器。 */}
      {topTab === 'my' && (
        <div className="page-shell">
          <CategoryTabs<MarketKind>
            items={
              enterpriseEdition
                ? [{ value: 'mcp', label: t('connectorMarket.tabs.mcp') }]
                : [
                    { value: 'plugin', label: t('connectorMarket.tabs.plugin') },
                    { value: 'mcp', label: t('connectorMarket.tabs.mcp') },
                  ]
            }
            value={myKind}
            onChange={onMyKindChange}
            wrapperTestId="connector-market-my-kind-tabs"
            itemTestId="connector-market-my-kind-tab"
          />
        </div>
      )}

      {/* 应用市场（原 'app' tab）入口见侧边栏 AppMarketPage；这里只渲染插件/MCP 列表 */}
          <CatalogCacheNotice cache={catalogCacheOf(topTab === 'my' ? (myKind === 'mcp' ? myConnectors : localPackages) : topTab === 'mcp' ? builtinConnectors : packages)} />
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
                return (
                  <MyMarketCard
                    key={connector.id}
                    title={connector.displayName}
                    tags={isPreset ? [t('connectorMarket.filters.preset')] : undefined}
                    description={connector.description ?? ''}
                    iconUrl={connector.icon ?? undefined}
                    state={isPreset ? 'connected' : cs}
                    busyKind={busyMap[connector.id] ?? busyMap[connector.runtimePackageName]}
                    onOpenDetail={() => onOpenConnectorDetail(connector.id)}
                    canOpenDetail={mcpInstalled || isPreset}
                    onUse={onUse ? () => onUse?.({ kind: 'mcp', id: connector.runtimePackageName }) : undefined}
                    onQuickInstall={
                      isPreset || cs === 'connected'
                        ? undefined
                        : () => handleConnectorQuickAdd(connector.id)
                    }
                    quickAction={mcpInstalled ? 'connect' : 'install'}
                    hideConnectedAction={isPreset ? !onUse : undefined}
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
                      onOpenDetail={() => onOpenSystemPluginDetail(pkg.id)}
                      headerAction={systemPluginHeaderAction(pkg)}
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
                    onOpenDetail={() => onOpenPluginDetail(pkg.id)}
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
                    onOpenDetail={() => onOpenConnectorDetail(connector.id)}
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
                    onOpenDetail={() => onOpenPluginDetail(pkg.id)}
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
                activeIsLoading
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
          />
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

function MenuItem({ label, onClick }: { label: string; onClick: () => void }) {
  return (
    <button type="button" role="menuitem" onClick={onClick} className="dropdown-menu-item">
      {label}
    </button>
  );
}
