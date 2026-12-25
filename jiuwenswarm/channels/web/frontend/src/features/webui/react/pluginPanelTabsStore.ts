/**
 * Owns plugin tabs for one panel region and conversation.
 *
 * The panel host can unmount without a page reload (hiding the workspace, narrow viewports,
 * leaving the chat page), so the added tabs live outside React. A reload seeds the right panel
 * with the previously opened plugin tabs. Discovery still controls which contributions can render.
 */

import { supportsWebUIExtensions } from '../../../edition';
import {
  EMPTY_WEBUI_PLUGIN_PANEL_TABS,
  selectNativeWebUIPanelTab,
  webUIPluginPanelIdFromTabId,
  webUIPluginPanelTabId,
  type WebUIPluginPanelTabsState,
} from './pluginPanelTabs.ts';
const rightPanelSlot = 'conversation.panel.right';
const storagePrefix = 'jiuwenswarm:conversation-panel:';

function panelPreferenceStorage(): Storage | null {
  if (typeof window === 'undefined') return null;
  // Desktop preferences survive restarts; browser tabs keep independent session preferences.
  return window.jiuwenDesktop?.isElectron ? window.localStorage : window.sessionStorage;
}

interface PanelPreference {
  expanded?: boolean;
  panelId: string | null;
  panelIds: readonly string[];
}

function loadPreference(sessionId?: string): PanelPreference {
  if (sessionId) {
    try {
      const storage = panelPreferenceStorage();
      if (!storage) return { panelId: null, panelIds: [] };
      const raw = storage.getItem(`${storagePrefix}state:${sessionId}`);
      if (raw !== null) {
        const saved = JSON.parse(raw) as Partial<PanelPreference> | null;
        const panelId = typeof saved?.panelId === 'string' && saved.panelId ? saved.panelId : null;
        const panelIds = Array.isArray(saved?.panelIds)
          ? [...new Set(saved.panelIds.filter((id) => typeof id === 'string' && id.length > 0))]
          : panelId ? [panelId] : [];
        return {
          expanded: typeof saved?.expanded === 'boolean' ? saved.expanded : undefined,
          panelId: panelId && panelIds.includes(panelId) ? panelId : null,
          panelIds,
        };
      }
      const expanded = storage.getItem(`${storagePrefix}expanded:${sessionId}`);
      const panelId = storage.getItem(`${storagePrefix}plugin:${sessionId}`) || null;
      return {
        expanded: expanded === 'true' ? true : expanded === 'false' ? false : undefined,
        panelId,
        panelIds: panelId ? [panelId] : [],
      };
    } catch {
      // Invalid or unavailable storage starts with the default preference.
    }
  }
  return { panelId: null, panelIds: [] };
}

export interface WebUIPluginPanelTabsStore {
  getState(): WebUIPluginPanelTabsState;
  getPreference(): PanelPreference;
  isTemporarilyCollapsed(): boolean;
  subscribe(listener: () => void): () => void;
  /** Apply a pure transition; an unchanged state reference does not notify subscribers. */
  update(
    updater: WebUIPluginPanelTabsState
      | ((current: WebUIPluginPanelTabsState) => WebUIPluginPanelTabsState),
  ): void;
  setExpanded(expanded: boolean): void;
  collapseTemporarily(): void;
  selectNative(expand?: boolean): void;
  dismissRestore(tabId: string): void;
  adopt(source: WebUIPluginPanelTabsStore): void;
  reset(): void;
}

export function createWebUIPluginPanelTabsStore(sessionId?: string): WebUIPluginPanelTabsStore {
  let preference = loadPreference(sessionId);
  // Native panels share the expansion preference, but must not wait for an unavailable plugin.
  if (!supportsWebUIExtensions()) preference = { expanded: preference.expanded, panelId: null, panelIds: [] };
  let temporarilyCollapsed = false;
  let state: WebUIPluginPanelTabsState = {
    ...EMPTY_WEBUI_PLUGIN_PANEL_TABS,
    tabs: preference.panelIds.map(webUIPluginPanelTabId),
    activeId: preference.panelId ? webUIPluginPanelTabId(preference.panelId) : null,
  };
  const listeners = new Set<() => void>();
  const notify = () => listeners.forEach((listener) => listener());
  const save = (next: PanelPreference) => {
    if (next.expanded === preference.expanded && next.panelId === preference.panelId
      && next.panelIds.length === preference.panelIds.length
      && next.panelIds.every((id, index) => id === preference.panelIds[index])) return;
    preference = next;
    if (!sessionId) return;
    try {
      const storage = panelPreferenceStorage();
      if (!storage) return;
      storage.setItem(`${storagePrefix}state:${sessionId}`, JSON.stringify(preference));
      storage.removeItem(`${storagePrefix}expanded:${sessionId}`);
      storage.removeItem(`${storagePrefix}plugin:${sessionId}`);
    } catch {
      // Keep the latest preference in memory.
    }
  };

  const update: WebUIPluginPanelTabsStore['update'] = (updater) => {
    const next = typeof updater === 'function' ? updater(state) : updater;
    if (next === state) return;
    const panelIds = next.tabs.flatMap((tabId) => {
      const panelId = webUIPluginPanelIdFromTabId(tabId);
      return panelId ? [panelId] : [];
    });
    const selectedId = next.activeId !== state.activeId
      ? next.activeId && webUIPluginPanelIdFromTabId(next.activeId)
      : preference.panelId;
    save({ ...preference, panelIds, panelId: selectedId && panelIds.includes(selectedId) ? selectedId : null });
    state = next;
    notify();
  };

  return {
    getState: () => state,
    getPreference: () => preference,
    isTemporarilyCollapsed: () => temporarilyCollapsed,
    subscribe: (listener) => {
      listeners.add(listener);
      return () => {
        listeners.delete(listener);
      };
    },
    update,
    setExpanded(expanded) {
      if (!temporarilyCollapsed && preference.expanded === expanded) return;
      temporarilyCollapsed = false;
      save({ ...preference, expanded });
      notify();
    },
    collapseTemporarily() {
      if (temporarilyCollapsed) return;
      temporarilyCollapsed = true;
      notify();
    },
    selectNative(expand) {
      if (expand) temporarilyCollapsed = false;
      state = selectNativeWebUIPanelTab(state);
      save({ ...preference, panelId: null, ...(expand ? { expanded: true } : {}) });
      notify();
    },
    dismissRestore(tabId) {
      if (state.activeId !== tabId) return;
      state = selectNativeWebUIPanelTab(state);
      notify();
    },
    adopt(source) {
      state = source.getState();
      temporarilyCollapsed = source.isTemporarilyCollapsed();
      save({ ...source.getPreference(), panelIds: [...source.getPreference().panelIds] });
      notify();
    },
    reset() {
      temporarilyCollapsed = false;
      state = EMPTY_WEBUI_PLUGIN_PANEL_TABS;
      save({ panelId: null, panelIds: [] });
      notify();
    },
  };
}

const stores = new Map<string, WebUIPluginPanelTabsStore>();

/** Move the draft workspace to its newly created conversation, then empty the draft. */
export function adoptConversationPanelState(sessionId: string): void {
  if (!sessionId || sessionId === 'new') return;
  const draft = getWebUIPluginPanelTabsStore(rightPanelSlot);
  getWebUIPluginPanelTabsStore(rightPanelSlot, sessionId).adopt(draft);
  draft.reset();
}

export function resetDraftConversationPanelState(): void {
  getWebUIPluginPanelTabsStore(rightPanelSlot).reset();
}

/** The conversation right panel keeps independent tab state for each session. */
export function getWebUIPluginPanelTabsStore(slotId: string, sessionId?: string | null): WebUIPluginPanelTabsStore {
  const scopedSessionId = slotId === rightPanelSlot && sessionId && sessionId !== 'new' ? sessionId : undefined;
  const key = JSON.stringify([slotId, scopedSessionId]);
  const existing = stores.get(key);
  if (existing) return existing;
  const store = createWebUIPluginPanelTabsStore(scopedSessionId);
  stores.set(key, store);
  return store;
}

/** Give a native page ownership for a conversation even when the panel host is currently unmounted. */
export function activateNativeWebUIPanel(slotId: string, sessionId: string, expand?: boolean): void {
  if (!sessionId || sessionId === 'new') return;
  getWebUIPluginPanelTabsStore(slotId, sessionId).selectNative(expand);
}

/** Give a native page ownership in the draft workspace before a conversation id is assigned. */
export function activateDraftNativeWebUIPanel(slotId: string, expand?: boolean): void {
  getWebUIPluginPanelTabsStore(slotId).selectNative(expand);
}

export function setConversationPanelExpanded(sessionId: string, expanded: boolean): void {
  getWebUIPluginPanelTabsStore(rightPanelSlot, sessionId).setExpanded(expanded);
}

export function clearConversationPluginPanelTabs(sessionId: string): void {
  const key = JSON.stringify([rightPanelSlot, sessionId]);
  stores.get(key)?.reset();
  stores.delete(key);
  try {
    const storage = panelPreferenceStorage();
    if (!storage) return;
    for (const field of ['state', 'expanded', 'plugin']) {
      storage.removeItem(`${storagePrefix}${field}:${sessionId}`);
    }
  } catch {
    // The in-memory store has already been released.
  }
}
