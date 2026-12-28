import { useSessionStore } from '../stores/sessionStore';
import { usePluginPackageStore } from '../stores/pluginPackageStore';
import { useConnectorStore } from '../stores/connectorStore';
import { useAgentCatalogStore } from '../stores/agentCatalogStore';
import { useWorkspaceStore } from '../stores/workspaceStore';
import { isEnterprise } from '../edition';
import {
  isPluginBlockedInWorkMode,
  isPresetConnectorSource,
} from '../features/equipmentMarketplace';

const NEW_CONVERSATION_ID = 'new';

/**
 * 会话内"扩展"面板（ChatPanel/ExtensionPickerPanel.tsx）的启用开关只在用户点击那一刻校验过
 * 一次连接态——sessionStore.enabledPlugins/enabledMcps 之后不随连接状态变化自动同步，如果这个
 * MCP 在别的地方被断开/删除、或插件被卸载，数组里的名字会一直留着，直到用户手动再点一次开关。
 * 2026-08-21 用户明确要求：不做"断连/卸载那一刻主动清理所有会话"的源头治理（改动面太大、跨
 * store 遍历所有 runtime），只在两处兜底校验：chat.send 组装参数前（useWebSocket.ts），以及
 * "扩展"面板每次拉到最新列表之后（ExtensionPickerPanel.tsx）。两处共用这一个函数，避免过滤逻辑
 * 分叉。
 *
 * 校验依据跟 ExtensionPickerPanel.tsx 面板本身"何时把开关渲染成可点"的判断完全一致：插件要
 * installed && connectionState==='connected'；MCP 要能在 connectorStore.connectors（builtin+
 * local 合并视图，见该 store 头注释）里查到且 connectionState==='connected'。
 * 企业版在「我的连接器」完整未筛选列表返回后，额外按 mineConnectorsFull 清理已撤销的预置项；
 * 单机版仍只走合并视图连接态，避免改变原有启用/发送行为。列表尚未返回时，仍保留未知名字。
 * 广场分页/搜索只改写 myConnectors，不覆盖这份完整快照。
 *
 * Work mode uses built-in TTSE; the code plugin is pruned even before catalog metadata arrives.
 * Equipment restoration also uses this gate so stale server selections cannot re-enable TTSE.
 *
 * 过滤掉的失效项会同步调用 removeEnabledPlugin/removeEnabledMcp 从这个会话的开关状态里摘除
 * （用户明确要求：让面板开关同步变回关闭，不要"发了但开关看着还是开着"的认知不一致）。
 */
export function pruneEnabledExtensions(sessionId: string): { plugins: string[]; mcps: string[] } {
  const sessionStore = useSessionStore.getState();
  const runtime = sessionStore.runtimes[sessionId];
  if (!runtime) return { plugins: [], mcps: [] };

  const { installed, connectionStateMap: pluginConnectionStateMap } = usePluginPackageStore.getState();
  const mcpConnectionByName = new Map(
    useConnectorStore.getState().connectors.map((c) => [c.name, c.connectionState]),
  );

  const plugins: string[] = [];
  for (const id of runtime.enabledPlugins) {
    if (isPluginBlockedInWorkMode(id, useWorkspaceStore.getState().workMode)) {
      sessionStore.removeEnabledPlugin(sessionId, id);
      continue;
    }
    const installedState = installed[id];
    const connectionState = pluginConnectionStateMap[id];
    // Metadata can arrive before the marketplace list after a page refresh.
    // Unknown is therefore preserved; only authoritative negative state is
    // pruned. The backend still performs the final install/connector gate.
    if (installedState !== false && (connectionState === undefined || connectionState === 'connected')) {
      plugins.push(id);
    } else {
      sessionStore.removeEnabledPlugin(sessionId, id);
    }
  }

  const connectorStore = useConnectorStore.getState();
  const mineByName = new Map(connectorStore.mineConnectorsFull.map((c) => [c.name, c]));
  const enterprise = isEnterprise();
  const retainMissingMcps = enterprise && shouldRetainSessionMcps(sessionId);
  const mcps: string[] = [];
  for (const name of runtime.enabledMcps) {
    if (enterprise && connectorStore.mineListLoaded) {
      const connector = mineByName.get(name);
      if (!connector || connector.conflictWithPreset === true) {
        if (retainMissingMcps) {
          mcps.push(name);
        } else {
          sessionStore.removeEnabledMcp(sessionId, name);
        }
        continue;
      }
      const preset = isPresetConnectorSource(connector.source);
      if (preset || connector.connectionState === 'connected') {
        mcps.push(name);
      } else {
        sessionStore.removeEnabledMcp(sessionId, name);
      }
      continue;
    }
    const connectionState = mcpConnectionByName.get(name);
    if (connectionState === undefined || connectionState === 'connected') {
      mcps.push(name);
    } else {
      sessionStore.removeEnabledMcp(sessionId, name);
    }
  }

  return { plugins, mcps };
}

function shouldRetainSessionMcps(sessionId: string): boolean {
  if (!sessionId || sessionId === NEW_CONVERSATION_ID) return false;
  const sessionStore = useSessionStore.getState();
  if (sessionStore.runtimes[sessionId]?.retainEnabledMcps) return true;
  const session = sessionStore.sessions.find((item) => item.session_id === sessionId);
  return (session?.message_count ?? 0) > 0;
}

/**
 * Whether a metadata-provided equipment snapshot may replace local state.
 *
 * The backend persists the snapshot only while handling `chat.send`
 * (`_ensure_chat_extensions`), and the route entry of a conversation created
 * from the connector market reads metadata around that send. A read served
 * before the persist returns the create-time snapshot (no `mcp` field yet), so
 * it is stale whenever a turn was in flight when the request was issued, a new
 * turn started after it, or the snapshot's turn still runs when the response
 * arrives. Applying it would clear the selection this client just hydrated;
 * the next restore outside a turn reads the persisted one.
 */
export function shouldApplyEquipmentSnapshot(params: {
  /** A turn is processing when the response arrives. */
  turnInFlight: boolean;
  /** A turn was processing when the metadata request was issued. */
  turnInFlightAtRequest: boolean;
  /** A new turn started after the request was issued. */
  turnStartedSinceRequest: boolean;
  extensionsHydrated: boolean;
}): boolean {
  const snapshotMayPrecedeEquipmentPersist =
    params.turnInFlight || params.turnInFlightAtRequest || params.turnStartedSinceRequest;
  return !(snapshotMayPrecedeEquipmentPersist && params.extensionsHydrated);
}

/**
 * 组装 chat.send（含 resume/激活确认等同族请求）里 plugin_names/mcp 这两个字段——语义见上面
 * 未完成会话状态恢复时不发送装备字段；恢复完成或用户明确操作后，plugin_names/mcp 均发送
 * 当前快照（含空数组）。因此缺省表示"保留后端当前状态"，空数组表示"明确清空"。
 *
 * 2026-08-25：所有会发出 chat.send 的地方都要调这个函数，不要各自重新手写一遍——之前
 * sendUserAnswer（ask-user 等交互确认 resume、activate_confirm 分支）、respondActivate、
 * sendStructuredChatContent 都是独立手写 payload，漏了这两个字段，导致 resume 后插件/MCP
 * 选中状态丢失（用户反馈：ask-user 工具被拒绝后自动 resume，chat.send 没带上 plugin_names/
 * mcp）。
 */
export function restoreSessionEquipment(
  sessionId: string,
  equipment: {
    agent_template_name?: string;
    plugin_names?: string[];
    mcp?: string[];
    preset_mcp_applied?: string[];
  },
  options?: { retainMcps?: boolean },
): void {
  const sessionStore = useSessionStore.getState();
  sessionStore.restoreSessionEquipment(sessionId, equipment);
  if (options?.retainMcps) sessionStore.setRetainEnabledMcps(sessionId, true);
  pruneEnabledExtensions(sessionId);
  const agentName = equipment.agent_template_name?.trim();
  if (agentName && sessionStore.getRuntime(sessionId)?.agentSelectionIntent.kind === 'keep') {
    // 快照里的专家可能已被删除：目录已加载时按专家是否仍存在分派——存在则按快照
    // 恢复选择，已删除则写入待解绑意图（见下方 else 分支）。目录未加载
    // （catalog 为 null，如刚刷新页面）时维持原行为，等输入区目录刷新兜底。
    const knownCatalog = useAgentCatalogStore.getState().catalog;
    const expertKnown = !knownCatalog
      || knownCatalog.some((item) => item.id === agentName || item.runtimePackageName === agentName);
    if (expertKnown) {
      sessionStore.setAgentSelectionIntent(sessionId, { kind: 'select', id: agentName });
    } else {
      // 目录已加载但快照引用的专家已被删除：不能停留在 keep——发送契约会省略
      // agent_template_name，服务端遇到缺失字段会从会话快照回填已删除的专家，
      // 首条消息直接报错。仅在服务端保留绑定的历史会话（本地从未有过选择记录）
      // 删除时的级联清理覆盖不到，只能在这里补上待解绑意图：落盘为哨兵活过刷新，
      // 首条 chat.send 显式携带空串解除挂载，发送成功后由 clearAgentSelectionIntent
      // 消费回 keep。
      sessionStore.setAgentSelectionIntent(sessionId, { kind: 'clear' });
    }
  }
}

export const ENTERPRISE_PRESET_MCP_UNAVAILABLE = 'enterprise_preset_mcp_unavailable';

/**
 * Turn off session switches named by an enterprise preset registration failure.
 *
 * Personal and local-config failures use the same error text without this code,
 * so they leave the session switches unchanged.
 */
export function disableUnavailableEnterprisePresets(
  sessionId: string,
  payload: { code?: unknown; mcp_names?: unknown },
): void {
  if (!sessionId || payload.code !== ENTERPRISE_PRESET_MCP_UNAVAILABLE) return;
  if (!Array.isArray(payload.mcp_names)) return;
  const store = useSessionStore.getState();
  for (const name of payload.mcp_names) {
    if (typeof name !== 'string') continue;
    const normalized = name.trim();
    if (normalized) store.removeEnabledMcp(sessionId, normalized);
  }
}

/**
 * Enterprise new-session send waits for the unpaged mine list so a revoked
 * preset is not carried just because the draft was sent before the preload
 * returned. Personal edition skips this wait.
 */
export async function prepareEnterpriseNewSessionExtensions(sessionId: string): Promise<void> {
  if (!isEnterprise() || sessionId !== NEW_CONVERSATION_ID) return;
  await useConnectorStore.getState().ensureFullMineList();
}

export function buildExtensionSendPayload(
  sessionId: string,
): { plugin_names?: string[]; mcp?: string[]; preset_mcp_applied?: string[] } {
  const runtime = useSessionStore.getState().runtimes[sessionId];
  if (!runtime?.extensionsHydrated) return {};
  const { plugins, mcps } = pruneEnabledExtensions(sessionId);
  // After a loaded list has been applied to this send, later template changes
  // must not rewrite an already active session's MCP selection.
  if (
    isEnterprise()
    && sessionId !== NEW_CONVERSATION_ID
    && useConnectorStore.getState().mineListLoaded
  ) {
    useSessionStore.getState().setRetainEnabledMcps(sessionId, true);
  }
  return {
    plugin_names: plugins,
    mcp: mcps,
    preset_mcp_applied: runtime.appliedPresetMcps ?? [],
  };
}
