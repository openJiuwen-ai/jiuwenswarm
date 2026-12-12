import { useSessionStore } from '../stores/sessionStore';
import { usePluginPackageStore } from '../stores/pluginPackageStore';
import { useConnectorStore } from '../stores/connectorStore';
import { useWorkspaceStore } from '../stores/workspaceStore';
import { isPluginBlockedInWorkMode } from '../features/equipmentMarketplace';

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

  const mcps: string[] = [];
  for (const name of runtime.enabledMcps) {
    const connectionState = mcpConnectionByName.get(name);
    if (connectionState === undefined || connectionState === 'connected') {
      mcps.push(name);
    } else {
      sessionStore.removeEnabledMcp(sessionId, name);
    }
  }

  return { plugins, mcps };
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
): void {
  const sessionStore = useSessionStore.getState();
  sessionStore.restoreSessionEquipment(sessionId, equipment);
  pruneEnabledExtensions(sessionId);
  const agentName = equipment.agent_template_name?.trim();
  if (agentName && sessionStore.getRuntime(sessionId)?.agentSelectionIntent.kind === 'keep') {
    sessionStore.setAgentSelectionIntent(sessionId, { kind: 'select', id: agentName });
  }
}

type DraftMcpChoice = {
  enabledMcps?: readonly string[];
  appliedPresetMcps?: readonly string[];
  extensionsHydrated?: boolean;
};

/**
 * Move the welcome-page connector choice onto the real session.
 *
 * Call `before-restore` first so a create-time snapshot cannot replace a
 * preset the draft already decided. Call `after-restore` so an explicit
 * decision, including turning every preset off, is what chat.send sends.
 * A draft that was never toggled still copies its current names. A draft
 * that was toggled sends that list even when it is empty.
 */
export function carryDraftMcpChoice(
  sessionId: string,
  draft: DraftMcpChoice | null | undefined,
  phase: 'before-restore' | 'after-restore',
): void {
  const store = useSessionStore.getState();
  for (const name of draft?.appliedPresetMcps ?? []) {
    store.markPresetMcpApplied(sessionId, name);
  }
  if (phase === 'before-restore' || !draft?.extensionsHydrated) {
    if (phase === 'after-restore') {
      for (const name of draft?.enabledMcps ?? []) store.addEnabledMcp(sessionId, name);
    }
    return;
  }
  const kept = (draft.enabledMcps ?? []).map((name) => name.trim()).filter(Boolean);
  store.markExtensionsHydrated(sessionId);
  store.clearEnabledMcps(sessionId);
  for (const name of kept) store.addEnabledMcp(sessionId, name);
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

export function buildExtensionSendPayload(
  sessionId: string,
): { plugin_names?: string[]; mcp?: string[]; preset_mcp_applied?: string[] } {
  const runtime = useSessionStore.getState().runtimes[sessionId];
  if (!runtime?.extensionsHydrated) return {};
  const { plugins, mcps } = pruneEnabledExtensions(sessionId);
  return {
    plugin_names: plugins,
    mcp: mcps,
    preset_mcp_applied: runtime.appliedPresetMcps ?? [],
  };
}
