import { openAssetPublish } from '../../features/assetPublishEvents';
import { canShowAssetPublish } from '../../features/assetPublishState';
import { formatUpdateTime } from '../../features/equipmentMarketplace';
import { isEnterprise } from '../../edition';
import { useEffect, useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { Unlink2, Trash2, Wrench, Terminal, AlertCircle, Info, ExternalLink, Pencil } from 'lucide-react';
// 2026-08-17：Trash2（原"卸载"按钮图标，按 source 分流 delete/disconnect）曾随彻底删除入口一起
// 移除。2026-08-19 用户明确要求恢复：自定义 MCP 断联态（已经解绑过一次）的按钮要变成真正的
// "卸载"（彻底删除，见 mcp.delete_custom），配图标也要换成垃圾桶——Unlink2 是"解绑"语义的图标，
// 用在"删除"上不对，见下方按钮渲染处的 icon 条件。
import { detailCacheKey, useConnectorStore } from '../../stores/connectorStore';
import { Button, DetailPromptChip, DetailSection, EntityHeader, PageCard } from '../ui';
import { MarkdownRenderer } from '../MarkdownRenderer';
import { ConnectTokenModal } from './ConnectTokenModal';
import { CliAuthModal } from './CliAuthModal';
import { ConfirmDialog } from './ConfirmDialog';
import { IconAvatar } from './Buttons';
import { canCancelConnect, deriveCardState, deriveMcpAvailability } from './mcpState';
import {
  getEquipmentDefaults,
  setEquipmentDefaults,
  type EquipmentDefaultsView,
} from '../../services/equipmentDefaultsApi';
import type {
  ConnectorConnectResponse,
  ConnectorIntegrationType,
} from '../../types/connector';
import BackIcon from '../../assets/work-mode/arrow-left.svg?react';
import PromptSendIcon from '../../assets/agent-management/prompt-send.svg?react';
import {
  detailShowSource,
  resolveDetailConnector,
  resolveDetailConnectorPersonal,
} from './resolveDetailConnector';

const MEMORY_CONNECTION = 'connectorMarket.detail.memoryConnection';
const MEMORY_MCP_URL = 'AGENT_MEMORY_MCP_URL';
const MEMORY_API_KEY = 'AGENT_MEMORY_API_KEY';

// integrationType 决定了这个 MCP 的接入方式（要不要走 CLI OAuth、有没有"连接"按钮），之前
// mcp.show 下发了这个字段但详情页完全没展示，用户看不出"为什么这个要跳浏览器授权""为什么那个
// 没有连接按钮"。只在这一个组件用，不抽到 mcpState.ts 那种跨组件共用的派生模块里。
function integrationTypeLabelKey(type: ConnectorIntegrationType): string {
  switch (type) {
    case 'cli':
      return 'connectorMarket.detail.integrationType.cli';
    case 'remote-mcp':
      return 'connectorMarket.detail.integrationType.remoteMcp';
    case 'skill-only':
      return 'connectorMarket.detail.integrationType.skillOnly';
    case 'stdio-mcp':
    default:
      return 'connectorMarket.detail.integrationType.stdioMcp';
  }
}

interface McpDetailPageProps {
  name: string;
  /** True when opened from「我的扩展」— prefer myConnectors in lookup order. */
  fromMy?: boolean;
  onBack: () => void;
  /** "会话使用"点击——真正入口是 ChatPanel 输入框的"+"面板，这里没有真实目的地。 */
  onUse?: () => void;
  /**
   * 点"试试这样用"下面的某个示例——真正跳转新建会话并把示例文案填进输入框，复用
   * App.tsx enterNewConversation 的 initialInputValue 机制（CronPanel「通过对话创建」
   * onCreateViaChat 就是这条路径，见 App.tsx:2431）。不传就退化成不可点击的纯展示 chip
   * （跟 onUse 一样，没有目的地就别装作能点）。
   *
   * 第二个参数 mcpName 是这个示例所属的 MCP 名字——2026-08-18 用户反馈：点示例能带上文案跳过去，
   * 但会话里没有自动选中这个 MCP，示例实际用不了。带上 mcpName 让 App.tsx 能同时把
   * initialEnabledMcps 一起传给 requestSessionNavigation（跟 initialInputValue 走的是同一条
   * NewConversationOptions 通道，两者本来就能同时带，只是这条调用之前没传第二个字段）。
   */
  onUseExample?: (text: string, mcpName: string, displayName?: string) => void;
  /**
   * "编辑"按钮——只对 connector.source==='customize' 展示（见下方 JSX 门控），真正的编辑表单
   * （RegisterMcpPage 复用，见该文件 editName prop）由父容器（ConnectorMarket/index.tsx）承接
   * 导航，这里只负责在点击时通知父层"要编辑我"。built_in 的 MCP 不可编辑，不传这个 prop 时按钮
   * 也不会渲染（跟 onUse/onUseExample 同款"没有目的地就不渲染"的可选 prop 处理）。
   */
  onEdit?: () => void;
}

// MCP 详情和插件详情结构不完全一样：只有"基本信息+工具列表"两组，没有技能/Rail/MCP 三组分类
// （那是插件包 plugin_packages.show 特有的字段）。
//
// 2026-08-15 按钮矩阵再整改（去除全局启用/禁用，见
// state-model-rectification-v2-remove-global-toggle.md）：原来的"解绑"（广场,可逆,需确认）和
// "删除"（我的,不可逆,需确认）两个按钮合并成一个统一的"卸载"按钮。
//
// 2026-08-17 按按钮矩阵 v2 最终态再改：详情页右上角"已安装+已连接"态只剩两个按钮——"解绑"和
// "会话使用"。"解绑"对预置和自定义 MCP 一视同仁，统一走 mcp.disconnect（断开连接，清 CredentialStore
// token，保留定义可重连，文档 §5.5），不再按 connector.source 分流到 mcp.delete_custom。
// 彻底删除（mcp.delete_custom）的 UI 入口整个移除——自定义 MCP 要彻底删，就先解绑（断连后仍在
// 列表里、可重连），不再有"一键不可逆删除"的路径。原 handleUninstall 里的 deleteConnector 分支
// 由此变成死代码，连同 store.deleteConnector action、connectorApi.deleteCustom、McpBusyKind 的
// 'delete' 取值、confirmUninstallCustomMcp 文案一起删除。
//
// "解绑"弹框确认后停留在详情页（不再 onBack 跳回列表）——disconnect 成功后 store 把
// connectionState 翻成 disconnected，详情页自动重渲染成"已安装+未连接"断联 banner + 红色"连接MCP"
// 按钮态（见下方 `installed && !linked` 那段 JSX），用户当场就能看到结果、直接重连。
//
// built_in 没有独立于 connection_state 的"是否装过"标记（deriveMcpAvailability 的已知限制，见
// mcpState.ts 头注释），实测过 mcp.show 对"从没连过"和"连过又解绑"两种预置 MCP 返回的数据完全
// 一样——所以预置 MCP 解绑后这里自然渲染成的是和"从没装过"一样的"未安装"态（安装按钮）。这是当前
// 数据模型下 source==='built_in' 分支的真实状态，用户已确认接受，**不额外加 source 判断特殊处理**
// （不做"预置解绑就退回列表"这种分流，交给下面的派生逻辑统一渲染，跟 customize 走同一套代码）。
//
// 详情页可达性：新方案要求"已安装+未连接"这个中间态也能打开详情页（展示断联 banner），
// 不再是旧版"不是 connected 就整个拒绝进入"，见 mcpState.ts deriveMcpAvailability。
//
// Enterprise only: fromMy 调整查找顺序；同 asset_id 多卡时 prefer installed。
// Personal keeps legacy first-match lookup so standalone behavior stays unchanged.
export function McpDetailPage({
  name,
  fromMy = false,
  onBack,
  onUse,
  onUseExample,
  onEdit,
}: McpDetailPageProps) {
  const { t, i18n } = useTranslation();
  const connector = useConnectorStore((s) => {
    const personalLists = [s.builtinConnectors, s.connectors, s.myConnectors];
    if (!isEnterprise()) {
      return resolveDetailConnectorPersonal(name, personalLists);
    }
    const lists = fromMy
      ? [s.myConnectors, s.connectors, s.builtinConnectors]
      : personalLists;
    return resolveDetailConnector(name, lists);
  });
  // Cache by runtime name + sourceId (enterprise multi-source); see detailCacheKey.
  // Preset show is unscoped: loadDetail writes the bare name. Reading with the
  // catalogue source id looks up a different slot, so the tools never render
  // and the page falls back to the list card ("Enterprise preset MCP").
  const runtimeName = connector?.runtimePackageName ?? name;
  const catalogSourceId = useConnectorStore((s) => s.catalogSourceId);
  const presetDetail = isEnterprise() && connector?.source === 'preset';
  const detailSourceId = presetDetail
    ? undefined
    : connector?.sourceId || catalogSourceId || undefined;
  const detailSource = detailShowSource(connector, isEnterprise());
  const detail = useConnectorStore(
    (s) => s.detailCache[detailCacheKey(runtimeName, detailSourceId, detailSource)],
  );
  const tools = detail?.tools;
  // mcp.show 一次性带回的预置技能（name+description），之前只用了同批返回的 tools，这份完全
  // 没消费出口——插件详情页（PluginDetailPage.tsx）有对称的"技能"分区，MCP 这边照抄视觉补上。
  const skills = detail?.skills;
  const loadDetail = useConnectorStore((s) => s.loadDetail);
  const connectAction = useConnectorStore((s) => s.connect);
  const installPackage = useConnectorStore((s) => s.installPackage);
  const uninstallPackage = useConnectorStore((s) => s.uninstallPackage);
  const disconnectAction = useConnectorStore((s) => s.disconnect);
  const cancelConnectAction = useConnectorStore((s) => s.cancelConnectAction);
  const deleteConnectorAction = useConnectorStore((s) => s.deleteConnector);
  const busyMap = useConnectorStore((s) => s.busyMap);
  const [installing, setInstalling] = useState(false);
  const [tokenTarget, setTokenTarget] = useState<ConnectorConnectResponse | null>(null);
  const [authTarget, setAuthTarget] = useState<ConnectorConnectResponse | null>(null);
  // 确认弹窗的语义（'unbind'=解绑 / 'delete'=彻底删除）在打开那一刻定格，弹窗四项内容只读这个
  // 快照，不读实时 isDeleteMode——disconnect 一发出 busyMap 就置位，cardState 翻成 'connecting'，
  // linked 随之为 false，自定义 MCP 的 isDeleteMode 在请求飞行中就会翻转；弹窗若读实时值，解绑
  // 过程中会变成"彻底删除"文案且按钮 busy 不可点、完成后又自动消失（issue #7472，2026-12-08 修）。
  // onConfirm 也随快照定格：飞行中若仍挂实时派生，弹窗里的确认动作会在用户不知情下从解绑变成真删除。
  const [confirmUnbindMode, setConfirmUnbindMode] = useState<'unbind' | 'delete' | null>(null);
  // 下方弹窗 JSX 的四项内容统一用这个快照判定，避免散写 `confirmUnbindMode === 'delete'`。
  const isDeleteConfirm = confirmUnbindMode === 'delete';
  const [busy, setBusy] = useState(false);
  const confirmActionRef = useRef(false);
  // One fresh mcp.show per preset open. A previous visit can cache tools: []
  // from before the server learned how to list preset tools; the short-circuit
  // in loadDetail would keep that empty card until a full reload.
  const presetRefreshKey = useRef<string | null>(null);

  // 全局默认装备开关的视图数据。defaults 为 null（get 未返回）时开关置灰且不参与
  // 切换——PUT 语义要求"完整期望清单"，读不到现有清单时盲开会把其他默认项清掉，
  // 宁可禁用也不盲写。get 失败时整块隐藏（网关未放行 RPC 时即此态），不展示禁用的
  // 错误态。挂载时读一次即可：runtime 集是用户标记（不随本页连接状态即时变化），
  // 断连后仍显示开启 + unavailable 提示，重进详情页自然刷新。
  const [defaultsView, setDefaultsView] = useState<EquipmentDefaultsView | null>(null);
  const [defaultsLoadFailed, setDefaultsLoadFailed] = useState(false);
  const [defaultsBusy, setDefaultsBusy] = useState(false);
  const [defaultsError, setDefaultsError] = useState<string | null>(null);
  useEffect(() => {
    let cancelled = false;
    getEquipmentDefaults()
      .then((view) => {
        if (!cancelled) setDefaultsView(view);
      })
      .catch(() => {
        if (!cancelled) setDefaultsLoadFailed(true);
      });
    return () => {
      cancelled = true;
    };
  }, []);

  // 卡片统一状态机（见 mcpState.ts）。busy 用 busyMap[name]。
  const detailBusyKind = busyMap[name] ?? busyMap[runtimeName];
  const cardState = connector
    ? deriveCardState({ connectionState: connector.connectionState, busy: detailBusyKind })
    : 'idle';
  // 详情页可达性：installed=能不能看到这个详情页（"已安装"，含"已安装但未连接"这个中间态），
  // linked=是否已连接（決定"会话使用"能不能点、要不要展示断联 banner）。见 mcpState.ts
  // deriveMcpAvailability 的详细说明。
  const { installed, linked } = connector
    ? deriveMcpAvailability(connector.installed, cardState)
    : { installed: false, linked: false };

  // 快照与实时状态不一致时自动关窗（PR #11933 检视意见）：弹窗打开期间连接态可能被后台
  // 刷新/其他端改写（多窗口同开、stdio 进程掉线等），确认动作的前提已不成立——
  // mode='unbind' 但实时已断开时，点确认会在 handleUnbind 的 !linked 守卫处静默无操作、
  // 弹窗滞留；customize 的 mode='delete' 前提是"已断联"，实时已重连则前提消失，继续确认
  // 会删掉一个已连接的连接器。hub 不参与 linked 互斥：hub 恒为卸载语义（isDeleteMode 与
  // linked 无关，见下方 isDeleteMode 注释），已连接的 hub 连接器走"卸载"是设计内路径，
  // 且详情页 uninstallPackage 是全目录唯一入口——不限定 customize 会把弹窗在打开瞬间关死，
  // 整条 hub 卸载路径失效（PR #11933 二次检视意见，High Priority）。
  // source 判断用 connector?.source 而非下方局部变量 isCustomize：那个 const 声明在
  // `if (!connector) return null` 之后，而 hooks 必须全部位于 early return 之前。
  // 飞行中（busy）不介入：disconnect 自己会把 linked 翻成 false，此刻关窗等于把原 bug
  // 换成"弹窗中途消失"；飞行结束由 handleUnbind/handleDelete 的 finally 正常关窗。
  // 关窗后页面立即渲染断联/重连 banner，状态变化自解释，无需额外提示。
  useEffect(() => {
    if (!confirmUnbindMode || busy) return;
    if (confirmUnbindMode === 'unbind' && !linked) setConfirmUnbindMode(null);
    // hub 恒为卸载语义，连接态打开删除弹窗是正常路径，不按 linked 关窗。
    if (confirmUnbindMode === 'delete' && linked && connector?.source === 'customize') {
      setConfirmUnbindMode(null);
    }
  }, [confirmUnbindMode, busy, linked, connector?.source]);

  // 2026-08-19 修根因：之前这个 effect 只依赖 [name, loadDetail]，"连接MCP"成功后
  // connectorStore.connect() 会 invalidateDetail(name) 清掉这份缓存（这一步本身是对的——连接后
  // 工具列表理应刷新），但停留在同一个详情页时 name 没变、loadDetail 这个函数引用也没变，这个
  // effect 根本不会重新跑，导致缓存清空后没人再去重新拉，工具/技能区块就那么空着，直到用户退出
  // 详情页重新进（组件重新挂载，effect 才会再跑一次）。现在把 detail 加进依赖——只要
  // 对应 source 的缓存槽变成 undefined（不管是最初挂载时没缓存，还是被 connect/disconnect 之类的
  // 操作清空），这个 effect 就会重新触发去重新拉，不用等重新挂载。
  useEffect(() => {
    // Need a catalogue card (or at least source_id) before calling mcp.show — enterprise
    // remote hub detail rejects requests without source_id. Presets resolve without it.
    if (!connector) return;
    // mcp.show 一次性带回 skills+tools（见文档 §5.2）；未安装 Hub 也走远程 get_detail。
    // 当前 source 的 cache key 有值时 loadDetail 自己的守卫会短路，不会产生多余请求。
    const sourceId = presetDetail ? undefined : detailSourceId;
    if (connector.source === 'hub' && !connector.installed && !sourceId) return;
    const showId =
      connector.source === 'hub' && !connector.installed
        ? connector.hubAssetId || connector.id
        : runtimeName;
    if (presetDetail) {
      if (presetRefreshKey.current === runtimeName) return;
      presetRefreshKey.current = runtimeName;
      loadDetail(runtimeName, { sourceId, id: showId, refresh: true });
      return;
    }
    if (!detail) {
      loadDetail(runtimeName, { sourceId, id: showId, source: detailSource });
    }
  }, [
    connector,
    connector?.source,
    connector?.sourceId,
    connector?.installed,
    connector?.hubAssetId,
    connector?.id,
    catalogSourceId,
    detailSourceId,
    detailSource,
    presetDetail,
    runtimeName,
    detail,
    loadDetail,
  ]);

  if (!connector) return null;

  const connectorId = connector.id;
  const connectorInstalled = connector.installed;
  const connectorSourceId = connector.sourceId;
  const connectorVersion = connector.version;
  const connectorPackageName = connector.runtimePackageName || connector.name;
  // 自定义 MCP 一旦断联（已经解绑过一次），右上角那个按钮的语义从"解绑"变成"卸载"（彻底删除，
  // mcp.delete_custom）——用普通变量而不是每处都重新读 connector.source/!linked，也顺便避开
  // 闭包里 TS 认不出 `connector` 已经非空narrow 的问题（handleUnbind/handleDelete 定义在下面，
  // 是嵌套函数，TS 不会把上面 `if (!connector) return null` 的窄化带进闭包）。
  const isCustomize = connector.source === 'customize';
  const isHub = connector.source === 'hub';
  // Preset detail chrome is enterprise-only; personal edition keeps prior actions.
  const isPreset = isEnterprise() && connector.source === 'preset';
  const isConflicted = isEnterprise() && connector.conflictWithPreset === true;
  // Presets are admin-delivered: no uninstall / disconnect / delete.
  // Conflicted leftovers stay removable, but a still-connected customize item
  // must unbind first. Treating it as delete-mode would open the confirm dialog
  // and the linked-customize guard would close it immediately.
  const isDeleteMode = !isPreset && (isHub || ((isCustomize || isConflicted) && !linked));
  const canConfigureMemory =
    connectorInstalled && !isCustomize && runtimeName === 'agent-memory' && connector.integrationType === 'remote-mcp';

  function editMemoryConnection() {
    setTokenTarget({
      type: 'credentials_required',
      requiredTokens: [MEMORY_MCP_URL, MEMORY_API_KEY],
      title: t(`${MEMORY_CONNECTION}.edit`),
      description: t(`${MEMORY_CONNECTION}.hint`),
      fields: {
        [MEMORY_MCP_URL]: {
          label: t(`${MEMORY_CONNECTION}.url`),
          placeholder: 'http://127.0.0.1:8138/mcp',
          type: 'text',
        },
        [MEMORY_API_KEY]: {
          label: t(`${MEMORY_CONNECTION}.key`),
          type: 'password',
        },
      },
    });
  }

  // ---- 全局默认装备开关的派生与切换 -----------------------------
  // connector.name 就是 state.json / defaults RPC 使用的运行时名（与扩展面板勾选、
  // chat.send mcp 字段同一标识，见 ExtensionPickerPanel 的 enabledMcps 用法）。早捕获
  // 成常量供闭包使用——`if (!connector) return null` 的窄化不会带进嵌套函数（同上）。
  const connectorName = connector.name;
  const runtimeDefaults = defaultsView?.runtime ?? [];
  const isDefaultOn = runtimeDefaults.includes(connectorName);
  const defaultsUnavailable = isDefaultOn
    ? (defaultsView?.unavailable ?? []).includes(connectorName)
    : false;
  const defaultSwitchDisabled = !linked || defaultsBusy || !defaultsView;
  const defaultSwitchTitle = !linked
    ? t('connectorMarket.detail.defaultSwitch.disabledDisconnected')
    : undefined;

  async function handleToggleDefault(next: boolean) {
    if (!defaultsView || defaultsBusy) return;
    const nextList = next
      ? Array.from(new Set([...runtimeDefaults, connectorName]))
      : runtimeDefaults.filter((n) => n !== connectorName);
    setDefaultsBusy(true);
    setDefaultsError(null);
    try {
      // set 是 PUT 语义：传完整期望清单。响应与 GET 同源（写后由后端按落盘
      // 状态组装，含 unavailable），整体替换本地视图即可。
      const resp = await setEquipmentDefaults(nextList);
      setDefaultsView(resp);
    } catch (err) {
      // 后端校验（未连接等）错误原样透出，hint 区红字显示；视图保持旧值不动。
      setDefaultsError(err instanceof Error ? err.message : String(err));
    } finally {
      setDefaultsBusy(false);
    }
  }
  // ---------------------------------------------------------------------------

  async function handleInstall() {
    setInstalling(true);
    if (!connectorInstalled) {
      const response = await installPackage(connectorId, {
        sourceId: connectorSourceId,
        versionId: connectorVersion,
        packageName: connectorPackageName,
      });
      setInstalling(false);
      if (!response) return;
      const connectResult = response.connect;
      if (connectResult?.credentialsRequired) {
        setTokenTarget(connectResult);
      } else if (connectResult?.type === 'auth_required') {
        setAuthTarget(connectResult);
      }
      return;
    }
    const response = await connectAction(runtimeName);
    setInstalling(false);
    if (!response) return;
    if (response.credentialsRequired) {
      setTokenTarget(response);
    } else if (response.type === 'auth_required') {
      setAuthTarget(response);
    }
  }

  // "使用"：只在已连接（linked）时可点（按钮本身按这个条件 disabled，见下方 JSX），直接跳转。
  // 2026-08-19 之前这里还有"未连接时点击自动先连接再跳转"的分支（配合 pendingUseAfterConnect
  // 标记），但用户明确要求断联态下"使用"整个置灰不可点，那条分支连同标记状态一起整个删除——
  // 不再有能触发它的入口，留着就是死代码。
  function handleUse() {
    onUse?.();
  }

  // "解绑"：对所有 MCP（预置/自定义）统一走 mcp.disconnect（清 CredentialStore token，保留
  // 定义可重连，文档 §5.5）。这个按钮只在"连接态点解绑"这一次会走这个函数——自定义 MCP 一旦
  // 断联，同一个按钮位置会切成 handleDelete（见下方 isDeleteMode），不会再回到 handleUnbind。
  // 2026-08-19 用户明确要求解绑后的落点按 source 分流：
  // - built_in（广场）：直接 onBack 回到进入前的列表页（不管是从"MCP广场"还是"我的扩展-MCP"进来，
  //   onBack 本来就是父容器传入的"回到来源列表"回调）。
  // - customize（我的）：不跳转，停留在详情页——disconnect 成功后 store 把 connectionState 翻成
  //   disconnected，下面 `installed && !linked` 那段断联 banner 会自动渲染出来，用户当场看到结果、
  //   直接重连、编辑，或者卸载（真删除，见 handleDelete）。
  async function handleUnbind() {
    if (confirmActionRef.current || !linked || busy || installing || cardState === 'connecting') return;
    confirmActionRef.current = true;
    setBusy(true);
    try {
      await disconnectAction(runtimeName);
    } finally {
      confirmActionRef.current = false;
      setBusy(false);
      setConfirmUnbindMode(null);
    }
    if (!isCustomize) {
      onBack();
    }
  }

  // "卸载"：只在自定义 MCP 已经断联的状态下出现（isDeleteMode），走 mcp.delete_custom 彻底删除
  // 配置/凭证/技能（文档 §5.7），不是"解绑"的同义词。2026-08-19 用户明确指出之前这个按钮虽然
  // 文案改了但底层还是调 disconnect（对已断联的 MCP 是个空操作），是真实 bug——删除成功后这个
  // MCP 在 store 里已经被摘除（deleteConnector 内部处理），详情页不能再停留在一个不存在的实体
  // 上，必须 onBack。
  async function handleDelete() {
    if (confirmActionRef.current) return;
    confirmActionRef.current = true;
    setBusy(true);
    let ok = false;
    try {
      ok = isHub
        // Only a source the card itself declares may narrow the uninstall: the
        // plaza's selected source is unrelated to a connector installed from "mine".
        ? await uninstallPackage(connectorId, { sourceId: connectorSourceId })
        : await deleteConnectorAction(runtimeName);
    } finally {
      confirmActionRef.current = false;
      setBusy(false);
      setConfirmUnbindMode(null);
    }
    if (ok) {
      onBack();
    }
  }

  const updatedAt = formatUpdateTime(connector.updateTime, i18n.language);

  return (
    <div className="flex min-h-0 flex-1 flex-col" data-testid="connector-market-mcp-detail">
      <button type="button" onClick={onBack} className="detail-back" data-testid="connector-market-mcp-detail-back">
        <BackIcon aria-hidden="true" />
        {t('connectorMarket.common.back')}
      </button>

      <div className="detail-body relative flex-1 min-h-0 overflow-y-auto pb-6">
        {/* 头部：与 skill/agent 详情共用的 EntityHeader（头像/标题 20px/30px/标签行/操作区）。
            2026-09-11 集成类型徽标从 titleEnd 移入 tags 标签行，统一走 EntityHeader 的
            结构化标签（.entity-header__tag 标准 tag 视觉），titleEnd 只留瞬态 error 提示 */}
        <EntityHeader
          testId="connector-market-mcp-detail-header"
          avatar={{ name: connector.displayName, iconUrl: connector.icon, testId: 'connector-market-mcp-detail-avatar' }}
          title={connector.displayName}
          titleTestId="connector-market-mcp-detail-name"
          tags={[
            {
              label: connector.source === 'hub'
                ? t('connectorMarket.detail.integrationType.hub')
                : t(integrationTypeLabelKey(connector.integrationType)),
              icon: detail?.cliSpecPresent ? <Terminal size={11} /> : undefined,
              testId: 'connector-market-mcp-detail-integration-type',
              variant: connector.integrationType,
              tooltip: detail?.cliSpecPresent ? t('connectorMarket.detail.cliSpecPresentHint') : undefined,
            },
          ]}
          titleEnd={
            cardState === 'error' ? (
              <span
                className="flex items-center gap-1 text-[12px] text-danger"
                data-testid="connector-market-mcp-detail-state-error"
              >
                <AlertCircle size={14} />
                {t('connectorMarket.card.stateError')}
              </span>
            ) : undefined
          }
          actions={
            /* 对齐 PluginDetailPage 头部操作区：容器/按钮统一走共享类 .detail-actions /
            .detail-action（见 index.css，发布/编辑/解绑为文字链接态、使用/安装为 28px 药丸），
            不再各写一套内联 Tailwind，保证 MCP 与插件详情页操作区视觉一致。 */
            <div className="detail-actions" data-testid="connector-market-mcp-detail-actions">
              {/* Enterprise has no Hub publish for connectors (same gate as Agent/Group detail). */}
              {canShowAssetPublish(connector.installed) && !isPreset && !isEnterprise() && (
                <button
                  type="button"
                  className="detail-action"
                  data-testid="connector-market-mcp-publish"
                  onClick={() => openAssetPublish({ kind: 'mcp', local_id: connector.id, avatar_url: connector.icon || undefined })}
                >
                  <PromptSendIcon aria-hidden="true" />
                  {t('skills.actions.publish')}
                </button>
              )}
              {/* 自定义 MCP 才能编辑（source==='customize'，built_in 没有可改的连接配置）——放在
              解绑左边，和"卸载/解绑的左边一个小编辑按键"的产品要求对齐。 */}
              {isCustomize && !isConflicted && connector.editable !== false && onEdit && (
                <button
                  type="button"
                  className="detail-action"
                  onClick={onEdit}
                  disabled={busy}
                  data-testid="connector-market-mcp-detail-edit"
                >
                  <Pencil size={14} />
                  {t('connectorMarket.card.edit')}
                </button>
              )}
              {installed && !isPreset && (
                // 2026-08-19 用户明确要求：自定义 MCP 断联态（isDeleteMode，即已经解绑过一次）这个
                // 按钮不只是文案变"卸载"，点击后要走真删除（handleDelete/mcp.delete_custom），图标也
                // 要换成垃圾桶 Trash2——Unlink2 是"解绑"语义，用在"删除"上不对。只在 isDeleteMode 时
                // 切换，built_in 走 error 态落进 installed&&!linked 时（"从没连上过"，不是"卸载"
                // 语境）维持原来的解绑图标/文案/行为。
                // Enterprise mcp_template presets: no unbind / uninstall (admin-delivered).
                <button
                  type="button"
                  className="detail-action"
                  onClick={() => setConfirmUnbindMode(isDeleteMode ? 'delete' : 'unbind')}
                  disabled={busy || installing || cardState === 'connecting' || (!isDeleteMode && !linked)}
                  data-testid="connector-market-mcp-detail-unbind"
                >
                  {isDeleteMode ? <Trash2 size={14} /> : <Unlink2 size={14} />}
                  {isDeleteMode ? t('connectorMarket.card.uninstall') : t('connectorMarket.card.unbind')}
                </button>
              )}
              {installed && onUse && !isConflicted && (
                // 2026-08-19 用户明确要求：断联态（installed && !linked）"使用"按钮要置灰不可点——
                // 未连接时点击会静默触发一次后台连接（handleUse 里 linked===false 分支）。收敛到
                // .detail-action--use 后禁用态样式（not-allowed + 弱化）由共享类统一处理，该类
                // hover 与底态同貌，不再有禁用态悬停变色问题。
                <button
                  type="button"
                  onClick={handleUse}
                  disabled={installing || !(linked || isPreset)}
                  className="detail-action detail-action--use"
                  data-testid="connector-market-mcp-detail-use"
                >
                  {t('connectorMarket.card.use')}
                </button>
              )}
              {!installed && !isPreset && !installing && (
                <button
                  type="button"
                  className="detail-action detail-action--install"
                  onClick={handleInstall}
                  data-testid="connector-market-mcp-detail-install"
                >
                  {cardState === 'error' ? t('connectorMarket.card.retry') : t('connectorMarket.card.install')}
                </button>
              )}
              {installing && (
                <button
                  type="button"
                  className="detail-action detail-action--install"
                  disabled
                  aria-busy="true"
                  data-testid="connector-market-mcp-detail-install"
                >
                  {t('connectorMarket.card.installing')}
                </button>
              )}
            </div>
          }
        />

        {isConflicted && (
          <div
            className="flex items-center gap-1.5 rounded-lg px-3 py-2 text-[13px] bg-secondary text-text-muted"
            role="status"
            data-testid="connector-market-mcp-detail-preset-conflict"
          >
            <Info size={14} />
            <span>{t('connectorMarket.presetConflict.notice')}</span>
          </div>
        )}

        {/* 尚未连接是普通状态，只有连接失败才使用错误样式。预置连接器无连接态，不展示断联条。 */}
        {!linked && !isPreset && !isConflicted && (
          <div
            className={`flex items-center gap-1.5 rounded-lg px-3 py-2 text-[13px] ${cardState === 'error' ? 'bg-danger-subtle text-danger' : 'bg-secondary text-text-muted'}`}
            role={cardState === 'error' ? 'alert' : 'status'}
            data-testid="connector-market-mcp-detail-disconnect-banner"
          >
            {cardState === 'error' ? <AlertCircle size={14} /> : <Info size={14} />}
            <span>{t(cardState === 'error' ? 'connectorMarket.card.stateError' : cardState === 'connecting' ? 'connectorMarket.card.connecting' : 'connectorMarket.detail.mcpDisconnectedBannerSelf')}</span>
            {cardState === 'connecting' && canCancelConnect(detailBusyKind) ? (
              <button
                type="button"
                onClick={() => void cancelConnectAction(runtimeName)}
                className="flex items-center gap-0.5 font-medium text-text-link hover:opacity-80"
                data-testid="connector-market-mcp-detail-cancel-connect"
              >
                {t('connectorMarket.cliAuth.cancelConnect')}
              </button>
            ) : (
              <button
                type="button"
                onClick={handleInstall}
                disabled={installing || busy || cardState === 'connecting'}
                className="flex items-center gap-0.5 font-medium text-[color:var(--color-chat-accent)] hover:opacity-80 disabled:opacity-60"
                data-testid="connector-market-mcp-detail-connect-mcp"
              >
                {t('connectorMarket.detail.connectMcp')}
                <ExternalLink size={12} />
              </button>
            )}
          </div>
        )}

        {/* 全局默认装备复选框（社区对齐形态：每个 MCP 一个
            "默认使用"复选框）。勾选=新会话默认勾选此连接器（state.json
            is_default），取消=恢复逐会话手动选择。断连/达上限时置灰；清单读取
            失败时整块隐藏；被标记但断连的项保持勾选态并提示"新会话会跳过"。 */}
        {!defaultsLoadFailed && (
          <div
            className="flex items-center justify-between gap-3 rounded-lg bg-secondary px-3 py-2 text-[13px]"
            data-testid="connector-market-mcp-detail-default-row"
          >
            <label
              className="flex shrink-0 cursor-pointer items-center gap-2 font-medium"
              title={defaultSwitchTitle}
              data-testid="connector-market-mcp-detail-default-label"
            >
              <input
                type="checkbox"
                checked={isDefaultOn}
                onChange={(e) => handleToggleDefault(e.target.checked)}
                disabled={defaultSwitchDisabled}
                className="h-3.5 w-3.5 rounded border-border"
                data-testid="connector-market-mcp-detail-default-checkbox"
              />
              {t('connectorMarket.detail.defaultSwitch.label')}
            </label>
            <span
              className={defaultsError ? 'text-danger' : 'text-text-muted'}
              data-testid="connector-market-mcp-detail-default-hint"
            >
              {defaultsError
                ? defaultsError
                : defaultsUnavailable
                  ? t('connectorMarket.detail.defaultSwitch.unavailableHint')
                  : t('connectorMarket.detail.defaultSwitch.hint')}
            </span>
          </div>
        )}

        {confirmUnbindMode && (
          // 2026-08-19：删除语义的弹窗要换成"彻底删除"的文案/确认动作（mcp.delete_custom，走
          // handleDelete），不能沿用 disconnect 那套"保留定义可重连"的措辞——两个操作后端语义
          // 完全不同，混着说会误导用户以为删除也能重连。
          // 2026-12-08：四项全部读打开时刻定格的 confirmUnbindMode（isDeleteConfirm），不再读实时
          // isDeleteMode——解绑飞行中它翻转时弹窗文案与动作保持不变，理由见 state 声明处注释。
          <ConfirmDialog
            title={
              isDeleteConfirm
                ? t('connectorMarket.confirmDeleteMcp.title', { name: connector.displayName })
                : t('connectorMarket.confirmUnbind.title', { name: connector.displayName })
            }
            message={
              isDeleteConfirm
                ? t('connectorMarket.confirmDeleteMcp.message')
                : t('connectorMarket.confirmUnbind.message')
            }
            confirmLabel={isDeleteConfirm ? t('connectorMarket.card.uninstall') : t('connectorMarket.card.unbind')}
            busy={busy}
            onCancel={() => setConfirmUnbindMode(null)}
            onConfirm={isDeleteConfirm ? handleDelete : handleUnbind}
          />
        )}

        <DetailSection
          titleTestId="connector-market-mcp-detail-basic-info-title"
          title={t('connectorMarket.detail.sections.basicInfo')}
        >
          {/* Hub 详情是 Markdown。普通 <p> 会把换行收成空格，# 和代码围栏也会原样显示。 */}
          <MarkdownRenderer
            content={detail?.description ?? connector.description ?? ''}
            className="chat-text chat-markdown"
            testId="connector-market-mcp-detail-basic-info"
          />
        </DetailSection>

        {updatedAt && (
          <DetailSection
            testId="connector-market-mcp-detail-update-time"
            titleTestId="connector-market-mcp-detail-update-time-title"
            title={t('connectorMarket.detail.updateTime')}
          >
            <p>{updatedAt}</p>
          </DetailSection>
        )}

        {detail?.examples && detail.examples.length > 0 && (
          <DetailSection
            titleTestId="connector-market-mcp-detail-examples-title"
            title={t('connectorMarket.detail.sections.examples')}
          >
            {/* 共享组件 ui/DetailPromptChip：icon 在右、与专家详情快捷输入完全同款；容器
              .detail-prompt-list 每项独占一行（限宽 696px）。可点态传 onClick（hover 描边+
              文字变 accent 蓝），不可点态退化为纯展示 span */}
            <div className="detail-prompt-list" data-testid="connector-market-mcp-detail-examples">
              {/* 未连接/连接失败态下，这个 MCP 在会话里根本用不了（跟顶部"会话使用"按钮的 linked
                门控是同一个判断），示例点了跳过去也没意义——之前只判断 onUseExample 有没有传，
                没管 MCP 当下能不能真用，2026-08-12 用户实测发现禁用态下示例还能点，改成两个
                条件都满足才可点。 */}
              {detail.examples.map((example) =>
                onUseExample && linked ? (
                  <DetailPromptChip
                    key={example}
                    text={example}
                    onClick={() => onUseExample(example, runtimeName, connector.displayName)}
                    testId="connector-market-mcp-detail-example"
                    variant={example}
                  />
                ) : (
                  <DetailPromptChip
                    key={example}
                    text={example}
                    testId="connector-market-mcp-detail-example"
                    variant={example}
                  />
                ),
              )}
            </div>
          </DetailSection>
        )}

        {canConfigureMemory && (
          <DetailSection
            title={t('connectorMarket.detail.sections.connectionConfig')}
            titleTestId="connector-market-memory-connection-title"
          >
            <div className="flex flex-col items-start gap-2">
              <p className="text-text-muted">{t(`${MEMORY_CONNECTION}.hint`)}</p>
              <Button
                size="sm"
                onClick={editMemoryConnection}
                disabled={busy || installing || cardState === 'connecting'}
                data-testid="connector-market-memory-connection-edit-button"
              >
                {t(`${MEMORY_CONNECTION}.edit`)}
              </Button>
            </div>
          </DetailSection>
        )}

        {connector.source === 'customize' && detail && (
          // 自定义 MCP 的连接配置只读展示，作为编辑前的概览——真正改配置走右上角"编辑"按钮
          // （2026-08-18 已接上，见 onEdit/RegisterMcpPage editName 回填），这里维持只读摘要，
          // 不在这块小卡片里直接改。env/headers 只展示 key，不展示 value——即使后端
          // 这两个字段是明文返回的（给编辑表单回填用），只读场景没必要把密钥渲染到页面上。
          <DetailSection
            titleTestId="connector-market-mcp-detail-connection-config-title"
            title={t('connectorMarket.detail.sections.connectionConfig')}
          >
            <div
              className="space-y-2 rounded-xl border border-border bg-card p-4 text-[12px] leading-5"
              data-testid="connector-market-mcp-detail-connection-config"
            >
              {detail.transport && (
                <div className="flex gap-2">
                  <span className="shrink-0 text-text-muted">{t('connectorMarket.detail.config.transport')}</span>
                  <span className="break-all text-text">{detail.transport}</span>
                </div>
              )}
              {detail.transport === 'stdio' ? (
                detail.command && (
                  <div className="flex gap-2">
                    <span className="shrink-0 text-text-muted">{t('connectorMarket.detail.config.command')}</span>
                    <span className="break-all font-mono text-text">
                      {detail.command}
                      {detail.args && detail.args.length > 0 ? ` ${detail.args.join(' ')}` : ''}
                    </span>
                  </div>
                )
              ) : (
                <>
                  {detail.url && (
                    <div className="flex gap-2">
                      <span className="shrink-0 text-text-muted">{t('connectorMarket.detail.config.url')}</span>
                      <span className="break-all font-mono text-text">{detail.url}</span>
                    </div>
                  )}
                  {detail.headers && Object.keys(detail.headers).length > 0 && (
                    <div className="flex gap-2">
                      <span className="shrink-0 text-text-muted">{t('connectorMarket.detail.config.headers')}</span>
                      <span className="break-all font-mono text-text">
                        {Object.keys(detail.headers)
                          .map((key) => `${key}=***`)
                          .join(', ')}
                      </span>
                    </div>
                  )}
                </>
              )}
              {detail.env && Object.keys(detail.env).length > 0 && (
                <div className="flex gap-2">
                  <span className="shrink-0 text-text-muted">{t('connectorMarket.detail.config.env')}</span>
                  <span className="break-all font-mono text-text">
                    {Object.keys(detail.env)
                      .map((key) => `${key}=***`)
                      .join(', ')}
                  </span>
                </div>
              )}
            </div>
          </DetailSection>
        )}

        {installed && skills && skills.length > 0 && (
          <DetailSection
            titleTestId="connector-market-mcp-detail-skills-title"
            title={t('connectorMarket.detail.sections.skills')}
          >
            {/* 技能卡片同样复用 ui/PageCard（字母头像走 EntityHeader 内置 EntityAvatar，
                PageCard 标准形态）；testid/variant 沿用原 CapabilityGrid 卡片（connector-market-mcp-detail-skill） */}
            <div
              className="grid grid-cols-1 gap-4 md:grid-cols-2 xl:grid-cols-3"
              data-testid="connector-market-mcp-detail-skills"
            >
              {skills.map((skill) => (
                <PageCard
                  key={skill.name}
                  avatar={{ name: skill.name }}
                  title={skill.name}
                  description={skill.description}
                  testId="connector-market-mcp-detail-skill"
                  variant={skill.name}
                />
              ))}
            </div>
          </DetailSection>
        )}

        {installed && tools && tools.length > 0 && (
          <DetailSection
            titleTestId="connector-market-mcp-detail-tools-title"
            title={t('connectorMarket.detail.sections.tools')}
          >
            {/* 工具卡片统一复用 ui/PageCard（列表页同款卡片组件），不改其任何样式；
              testid/variant 沿用原 CapabilityGrid 卡片（connector-market-mcp-detail-tool） */}
            <div
              className="grid grid-cols-1 gap-4 md:grid-cols-2 xl:grid-cols-3"
              data-testid="connector-market-mcp-detail-tools"
            >
              {tools.map((tool) => (
                <PageCard
                  key={tool.name}
                  avatar={<IconAvatar icon={<Wrench size={21} />} />}
                  title={tool.name}
                  description={tool.description}
                  testId="connector-market-mcp-detail-tool"
                  variant={tool.name}
                />
              ))}
            </div>
          </DetailSection>
        )}

        {tokenTarget && (
          <ConnectTokenModal
            name={runtimeName}
            displayName={connector.displayName}
            iconUrl={connector.icon ?? undefined}
            response={tokenTarget}
            onCancel={() => setTokenTarget(null)}
            onConnected={() => setTokenTarget(null)}
          />
        )}

        {authTarget && (
          <CliAuthModal
            name={runtimeName}
            initial={authTarget}
            onCancel={() => setAuthTarget(null)}
            onConnected={() => setAuthTarget(null)}
          />
        )}
      </div>
    </div>
  );
}
