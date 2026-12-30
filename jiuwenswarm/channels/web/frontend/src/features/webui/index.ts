/**
 * 业务侧公开接口：组装入口、Provider/Host、渲染注册表与适配器契约。
 * 协议处理、接入适配与 Runtime 内部实现不在公开面内，业务页面不要依赖。
 */

export { createWebUIAppRuntime } from './assembly/index.ts';
export type { WebUIAppRuntime, WebUIAppRuntimeOptions } from './assembly/index.ts';

export {
  WebUIProvider,
  useOptionalWebUIAppContext,
  useWebUIRendererRegistry,
  useWebUIRuntime,
} from './react/WebUIProvider.tsx';
export type { WebUIAppContextValue, WebUIProviderProps } from './react/WebUIProvider.tsx';
export { WebUIAppRoot } from './react/WebUIAppRoot.tsx';
export type { WebUIAppRootProps } from './react/WebUIAppRoot.tsx';
export { WebUIEntryHost } from './react/WebUIEntryHost.tsx';
export type { WebUIEntryHostProps } from './react/WebUIEntryHost.tsx';
export { WebUIBackgroundHost } from './react/WebUIBackgroundHost.tsx';
export type { WebUIBackgroundHostProps } from './react/WebUIBackgroundHost.tsx';
export { WebUIAppearanceHost } from './react/WebUIAppearanceHost.tsx';
export {
  DEFAULT_BRAND_LOGO,
  DEFAULT_BRAND_NAME,
  useAppearancePart,
  useBrandIdentity,
  useBrandImage,
} from './react/appearanceBrand.tsx';
export { localizedText, welcomeSuffix } from './appearance/appearance.ts';
export { parseColor, readableHighlight } from './appearance/derive.ts';
export type { WebUIHighlightScope, WebUIIdentity, WebUIMascot, WebUIWelcome } from './appearance/appearance.ts';
export { WebUISplashGate } from './react/WebUISplashGate.tsx';
export type { WebUISplashGateProps } from './react/WebUISplashGate.tsx';
export type { WebUIAppearanceHostProps } from './react/WebUIAppearanceHost.tsx';
export { WebUIHost } from './react/WebUIHost.tsx';
export type { WebUIHostProps } from './react/WebUIHost.tsx';
export { WebUISlotProvider } from './react/WebUISlotProvider.tsx';
export { WebUINavigationHost, WebUIPageHost } from './react/WebUINavigation.tsx';
export { useWebUISlotContext } from './react/WebUISlotContext.ts';
export { AnchoredMenu } from './react/AnchoredMenu.tsx';
export type { AnchoredMenuProps } from './react/AnchoredMenu.tsx';
export type { WebUIModeSelection, WebUIPageTarget } from './react/WebUISlotContext.ts';
export { useWebUISlot } from './react/useWebUISlot.tsx';
export type { SelectItemOption } from './catalog/components/selectItem.ts';
export { resolveLocalizedText } from './renderer/useLocalizedText.ts';
export type { UseWebUISlotOptions, UseWebUISlotResult, WebUISlotEntry } from './react/useWebUISlot.tsx';
export {
  APPLICATION_MENU_MAIN_SLOT,
  APPLICATION_MENU_SLOT,
  ApplicationMenuProvider,
  useApplicationMenu,
} from './react/useApplicationMenu.tsx';
export type {
  ApplicationMenuProviderProps,
  UseApplicationMenuOptions,
  UseApplicationMenuResult,
} from './react/useApplicationMenu.tsx';
export { DEFAULT_MENU_MAX_VISIBLE, computeMenuLayout } from './react/menuLayout.ts';
export type { ApplicationMenuMode, MenuLayoutResult, MenuPolicy, UnifiedMenuItem } from './react/menuLayout.ts';
export {
  TASK_MODE_MAIN_SLOT,
  TASK_MODE_MENU_SLOT,
  useWebUIModeItems,
} from './react/useWebUIModeItems.tsx';
export type { WebUIModeMenuItem } from './react/useWebUIModeItems.tsx';
export { WEBUI_ICONS } from './icons/registry.generated.ts';
export { useWebUIPanels } from './react/useWebUIPanels.tsx';
export type { WebUIPanelEntry, WebUIPanelOpenTarget } from './react/useWebUIPanels.tsx';
export { useWebUIPluginPanelTabs } from './react/useWebUIPluginPanelTabs.tsx';
export type {
  UseWebUIPluginPanelTabsOptions,
  WebUIPluginPanelTab,
  WebUIPluginPanelTabs,
} from './react/useWebUIPluginPanelTabs.tsx';
export { WebUIPluginPanelHome } from './react/WebUIPluginPanelHome.tsx';
export type { WebUIPluginPanelHomeProps } from './react/WebUIPluginPanelHome.tsx';

export { createRendererRegistry } from './renderer/index.ts';
export { createComponentRendererRegistry } from './renderer/adapters/componentRegistry.ts';
export type {
  WebUIAdapterContext,
  WebUIAdapterProps,
  WebUIComponentAdapter,
  WebUIRendererRegistry,
  WebUIComponentStyle,
  WebUIStyleOverrides,
} from './renderer/index.ts';

export type {
  WebUIInteractionIntent,
  WebUIInteractionReceipt,
  WebUIInteractionResult,
  WebUIInteractionStatus,
  WebUINormalizedNode,
  WebUINormalizedTarget,
} from './contracts/index.ts';
export type { WebUICatalog, WebUIComponentRule, WebUIPropRule, WebUISlotRule } from './catalog/index.ts';
export {
  browserClientCapabilities,
  clearPanelNavigationSession,
  createClientCapabilityHost,
  emitFileSignal,
  emitHostPanelSignal,
  emitModeSignal,
  emitSubagentSignal,
  emitToolCallSignal,
  emitToolDoneSignal,
  matchesOpenWhenToken,
  normalizeSignalCandidates,
  requestHostPanelOpen,
  resetHostPanelSignals,
} from './client/index.ts';
export type {
  ClientDeclarationSnapshot,
  HostPanelOpenTarget,
  HostPanelSignalEvent,
  HostPanelSignalInput,
  PanelOpenRequest,
  RequestBinding,
} from './client/index.ts';
