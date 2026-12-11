import { useRef, useState } from 'react';
import { equipmentListFilter } from '../../features/equipmentMarketplace';
import { useConnectorStore } from '../../stores/connectorStore';
import type { ConnectorConnectResponse, ConnectorSummary } from '../../types/connector';
import { ConnectTokenModal } from './ConnectTokenModal';
import { CliAuthModal } from './CliAuthModal';

/**
 * 专家与插件装备-前端接口_v2.md §1.6.2「连接续跑」的前端实现：对一组 pending connector 名单
 * 串行调 mcp.connect，遇到 credentials_required/auth_required 就弹对应弹窗，弹窗关闭（成功）后
 * 继续下一个，全部连完调用方传入的 onAllConnected（装备侧对应 §1.6.3 幂等重试 install /
 * §1.6.4 只刷新 list/show，两种收尾都由调用方决定，这个 hook 只管连接本身）。
 *
 * `PluginDetailPage.tsx`（详情页安装/重连）、`ExtensionPickerPanel.tsx`（扩展面板行内重连）
 * 和专家安装的 pending 续跑都走这套逻辑。Hub 依赖未安装时不能直接 mcp.connect（本地没有包），
 * 先 mcp.install，已装的仍只 connect。
 *
 * 2026-08-31 修死循环：某个 pending connector 硬失败（connect() 返回 null，比如依赖的 MCP 根本
 * 连不上）或用户中途关掉授权弹窗时，这个 hook 以前只是静默 setQueue(null) 收摊，既不通知调用方、
 * 也不碰驱动它的 installPendingMap。而插件侧三处调用点都是「effect 侦测到 installPendingMap[id]
 * 非空就 start()」的写法——名单没被清掉，effect 就会反复重启连接续跑（MarketplacePage 那处
 * effect 依赖里还有 flow.active，active 一变 false 直接又触发 → 死循环狂打 mcp.connect）。
 * 加一个 onAborted 回调，硬失败/用户取消时触发，调用方在里面 clearInstallPending(id) 让 effect
 * 条件转 false，安装到此终止，用户处理好依赖后再手动重来。
 */
/** onAborted 的中止原因：连接硬失败，还是用户主动关掉授权弹窗。 */
export type PendingConnectorAbortReason = 'failed' | 'cancelled';

export interface PendingConnectorFlow {
  /** 是否正处于连接续跑中（用于按钮 disabled/loading 态）。 */
  active: boolean;
  tokenTarget: { name: string; response: ConnectorConnectResponse } | null;
  authTarget: { name: string; response: ConnectorConnectResponse } | null;
  /** 开始对这组名单串行连接。已有流程在跑（含停在授权弹窗等待用户输入）时拒绝新流程并
   * 返回 false；调用方据返回值决定要不要点亮本地 busy 态，避免被拒绝的卡片卡在「连接中」。 */
  start: (names: string[]) => boolean;
  /** 用户主动取消（关闭弹窗）：中止续跑，不调 onAllConnected。 */
  cancel: () => void;
  handleTokenCancel: () => void;
  handleTokenConnected: () => void;
  handleAuthCancel: () => void;
  handleAuthConnected: () => void;
}

function findStoredConnector(name: string): ConnectorSummary | undefined {
  const state = useConnectorStore.getState();
  return [...state.connectors, ...state.builtinConnectors, ...state.myConnectors].find(
    (item) =>
      item.name === name || item.runtimePackageName === name || item.id === name || item.hubAssetId === name,
  );
}

async function ensurePendingConnector(name: string): Promise<ConnectorConnectResponse | null> {
  const store = useConnectorStore.getState();
  let connector = findStoredConnector(name);
  if (!connector) {
    // Enterprise catalogue (filter=hub) requires source_id; align with ConnectorMarket
    // index / MarketplacePage. Personal catalogSourceId stays null → undefined.
    await store.loadList(equipmentListFilter('mcp', 'catalog'), {
      silent: true,
      sourceId: store.catalogSourceId || undefined,
    });
    connector = findStoredConnector(name);
  }
  const assetId =
    connector && !connector.installed && (connector.source === 'hub' || connector.hubAssetId)
      ? (connector.hubAssetId || connector.id).trim()
      : '';
  if (assetId) {
    const installed = await store.installPackage(assetId);
    if (!installed) return null;
    const fromInstall = installed.connect;
    if (
      fromInstall &&
      (fromInstall.type === 'connected' ||
        fromInstall.type === 'auth_required' ||
        fromInstall.type === 'credentials_required' ||
        fromInstall.credentialsRequired)
    ) {
      return fromInstall;
    }
  }
  return store.connect(name);
}

export function usePendingConnectorFlow(
  onAllConnected: () => void,
  onAborted?: (reason: PendingConnectorAbortReason) => void,
): PendingConnectorFlow {
  const [queue, setQueue] = useState<string[] | null>(null);
  const [tokenTarget, setTokenTarget] = useState<{ name: string; response: ConnectorConnectResponse } | null>(null);
  const [authTarget, setAuthTarget] = useState<{ name: string; response: ConnectorConnectResponse } | null>(null);
  // 单飞守卫（2026-12-09 修并发交错）：一条连接链从 start 起到终结点（连完 / 硬失败 / 用户取消，
  // 含停在授权弹窗等待输入的窗口）期间拒绝新的 start。两条链并发会交错覆写共享状态——后 start
  // 的链把 queue 与 token/auth 弹窗顶掉（前一条等在弹窗里的连接器再也没人管）、前一条先收尾还会
  // 把 onAllConnected 提前打出去，调用方据此认为全部连完而名单里的连接器静默没连。McpPickerDrawer
  // 的连接按钮只 disable 自己那张卡，用户在 await 窗口内点另一张卡就能触发；部分调用方的
  // start 调用点（如 AgentManagementPanel.handleReconnect）没有任何 active 检查。守卫用 ref
  // 不用 state：connectNext 在第一个 await 前就同步 setQueue，commit 后的第二次点击看 state
  // 也能拦，但不依赖这个批处理时序更稳。
  const flowBusyRef = useRef(false);

  async function connectNext(remaining: string[]) {
    if (remaining.length === 0) {
      flowBusyRef.current = false;
      setQueue(null);
      onAllConnected();
      return;
    }
    const [name, ...rest] = remaining;
    setQueue(remaining);
    const response = await ensurePendingConnector(name);
    if (!response) {
      // 硬失败：store 已经把 error 写进 connectorStore.error，顶层会弹红色 Toast，这里只需
      // 中止续跑，不重复展示错误（同款处理见 McpDetailPage.tsx handleInstall 的既有逻辑）。
      // onAborted 让调用方清掉驱动 effect 的 pending 名单，否则 effect 会反复重启这个流程
      // （2026-08-31 修死循环，见文件头注释）。
      flowBusyRef.current = false;
      setQueue(null);
      onAborted?.('failed');
      return;
    }
    if (response.credentialsRequired) {
      setQueue(rest);
      setTokenTarget({ name, response });
      return;
    }
    if (response.type === 'auth_required') {
      setQueue(rest);
      setAuthTarget({ name, response });
      return;
    }
    // type === 'connected'：直接连下一个。
    void connectNext(rest);
  }

  function start(names: string[]) {
    if (flowBusyRef.current) return false;
    flowBusyRef.current = true;
    void connectNext(names);
    return true;
  }

  function cancel() {
    const wasActive = flowBusyRef.current || queue !== null || tokenTarget !== null || authTarget !== null;
    flowBusyRef.current = false;
    setQueue(null);
    setTokenTarget(null);
    setAuthTarget(null);
    // 用户中途关掉授权弹窗也要通知调用方清 pending 名单，否则 effect 会立刻把同一个流程再拉起来、
    // 弹窗又冒出来，用户根本关不掉（2026-08-31 修死循环）。
    if (wasActive) onAborted?.('cancelled');
  }

  function handleTokenCancel() {
    cancel();
  }

  function handleTokenConnected() {
    const rest = queue ?? [];
    setTokenTarget(null);
    void connectNext(rest);
  }

  function handleAuthCancel() {
    cancel();
  }

  function handleAuthConnected() {
    const rest = queue ?? [];
    setAuthTarget(null);
    void connectNext(rest);
  }

  return {
    active: queue !== null,
    tokenTarget,
    authTarget,
    start,
    cancel,
    handleTokenCancel,
    handleTokenConnected,
    handleAuthCancel,
    handleAuthConnected,
  };
}

/**
 * usePendingConnectorFlow 的弹窗渲染部分。展示用的 displayName/icon 从 connectorStore 按 name
 * 查（pending_connectors 里的名字对应的 MCP 通常已经在 mcp.list 里，查不到就退化成直接显示
 * name，不阻塞连接本身）。
 */
export function PendingConnectorModals({ flow }: { flow: PendingConnectorFlow }) {
  const connectors = useConnectorStore((s) => s.connectors);
  if (!flow.tokenTarget && !flow.authTarget) return null;
  const target = flow.tokenTarget ?? flow.authTarget;
  const connector = target ? connectors.find((c) => c.name === target.name) : undefined;
  return (
    <>
      {flow.tokenTarget && (
        <ConnectTokenModal
          name={flow.tokenTarget.name}
          displayName={connector?.displayName ?? flow.tokenTarget.name}
          iconUrl={connector?.icon ?? undefined}
          response={flow.tokenTarget.response}
          onCancel={flow.handleTokenCancel}
          onConnected={flow.handleTokenConnected}
        />
      )}
      {flow.authTarget && (
        <CliAuthModal
          name={flow.authTarget.name}
          initial={flow.authTarget.response}
          onCancel={flow.handleAuthCancel}
          onConnected={flow.handleAuthConnected}
        />
      )}
    </>
  );
}
