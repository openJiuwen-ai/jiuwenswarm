import { createCatalog } from '../../src/features/webui/catalog/types.ts';
import { componentCatalog as contractCatalog } from '../../src/features/webui/catalog/componentCatalog.ts';
import { componentRendererRegistry } from '../../src/features/webui/renderer/adapters/componentRegistry.ts';

export { componentRendererRegistry };
export * from '../../src/features/webui/iframeMessageBridge.ts';
export { usePluginTrajectorySelection } from '../../src/features/trajectory/usePluginTrajectorySelection.ts';
export { buttonIcon } from '../../src/features/webui/renderer/adapters/webuiButton/buttonIcon.tsx';
export { browserClientCapabilities } from '../../src/features/webui/client/browserClient.ts';
export { GatewayImage } from '../../src/features/webui/client/GatewayResources.tsx';
export const componentCatalog = createCatalog({
  components: componentRendererRegistry.list().map((name) => {
    const rule = contractCatalog.getComponent(name);
    if (!rule) throw new Error(`Missing component rule: ${name}`);
    return rule;
  }),
  slots: contractCatalog.listSlots(),
});
export { createProtocolPipeline } from '../../src/features/webui/protocol/process.ts';
export { WebUISchemaRenderer, assertCatalogMatchesRegistry, WebUIContentActivity } from '../../src/features/webui/renderer/index.ts';
export { WebUIBox, resolveBoxLayout } from '../../src/features/webui/renderer/adapters/webuiBox/WebUIBox.tsx';
export { webUIInstanceKey } from '../../src/features/webui/contracts/normalized.ts';
export { createWebUIRuntime } from '../../src/features/webui/runtime/index.ts';
export { WebUIExtensionView } from '../../src/features/webuiExtensionsV2/WebUIExtensionView.tsx';
export { WebUIRegistry } from '../../src/features/webuiExtensionsV2/webuiRegistry.ts';
export { useChatStore } from '../../src/stores/chatStore.ts';
export { createWebUIAppRuntime } from '../../src/features/webui/assembly/index.ts';
export { createMockTransport } from '../../src/features/webui/transport/index.ts';
export { WebUIHost } from '../../src/features/webui/react/WebUIHost.tsx';
export { WebUIEntryHost } from '../../src/features/webui/react/WebUIEntryHost.tsx';
export { WebUIBackgroundHost } from '../../src/features/webui/react/WebUIBackgroundHost.tsx';
export { setFavicon, WebUIAppearanceHost } from '../../src/features/webui/react/WebUIAppearanceHost.tsx';
export * as appearanceModule from '../../src/features/webui/appearance/index.ts';
export * as splashModule from '../../src/features/webui/splash/index.ts';
export * as brandModule from '../../src/features/webui/react/appearanceBrand.tsx';
export { WelcomeHeading, WelcomeMascot, BEE_ANIMATION_DURATION } from '../../src/components/ChatPanel/WelcomeBrand.tsx';
export { SidebarBrandLogo } from '../../src/components/SessionSidebar/SidebarBrandLogo.tsx';
export { NeutralBrand, WebUISplashGate } from '../../src/features/webui/react/WebUISplashGate.tsx';
export { SplashGateContext } from '../../src/features/webui/react/splashGateContext.ts';
export { MediaSurfacePolicyContext } from '../../src/features/webui/renderer/adapters/webuiMediaSurface/hostPolicy.ts';
export { WebUIProvider } from '../../src/features/webui/react/WebUIProvider.tsx';
export { ApplicationPresentationHost } from '../../src/features/webui/presentation/ApplicationPresentationHost.tsx';
export { SystemPluginRecoverySettings } from '../../src/features/settings/modules/systemPluginRecovery/SystemPluginRecoverySettings.tsx';
export { WebUISlotProvider } from '../../src/features/webui/react/WebUISlotProvider.tsx';
export { WebUINavigationHost, WebUIPageHost } from '../../src/features/webui/react/WebUINavigation.tsx';
export { acquireSlotOwner, serializeSlotMountOptions } from '../../src/features/webui/react/slotOwnerPool.ts';
export { classifySlotInstances, classifyShownInstances, selectSlotInstances } from '../../src/features/webui/react/slotSelection.ts';
export { useWebUISlot } from '../../src/features/webui/react/useWebUISlot.tsx';
export { computeMenuLayout, DEFAULT_MENU_MAX_VISIBLE } from '../../src/features/webui/react/menuLayout.ts';
export {
  ApplicationMenuProvider,
  useApplicationMenu,
  APPLICATION_MENU_SLOT,
  APPLICATION_MENU_MAIN_SLOT,
} from '../../src/features/webui/react/useApplicationMenu.tsx';
export { SessionSidebar } from '../../src/components/SessionSidebar/index.tsx';
export { JiuwenMateRail } from '../../src/features/jiuwenmate/components/JiuwenMateRail.tsx';
export { WebUIExtensionRoot } from '../../src/features/webuiExtensionsV2/WebUIExtensionRoot';
export { AnchoredMenu } from '../../src/features/webui/react/AnchoredMenu.tsx';
export { WebUIThemeProvider, resolveWebUITheme } from '../../src/features/webui/react/WebUIThemeProvider.tsx';
export { default as i18n } from '../../src/i18n/index.ts';
export { FileTree } from '../../src/features/webui/renderer/adapters/webuiFileTree/FileTree.tsx';
export { createComponentState } from '../../src/features/webui/renderer/componentState.ts';
export { orderSettingsNodes, composePluginSettings } from '../../src/features/settings/registry/pluginLocations.ts';
export { readSettingsCatalog } from '../../src/features/settings/registry/usePluginSettings.tsx';
export { readPreference, writePreference } from '../../src/features/webui/client/preferences.ts';
export { usePluginSettings, usePluginSettingsCatalogWarmup } from '../../src/features/settings/registry/usePluginSettings.tsx';
export {
  notifyPluginPackagesChanged,
  pluginSettingsCatalogStore,
} from '../../src/features/settings/registry/pluginSettingsCatalog.ts';
export { SettingsServicesProvider } from '../../src/features/settings/services/SettingsServicesProvider.tsx';
export {
  clearPanelNavigationSession,
  panelNavigation,
  requestHostPanelOpen,
  requestPanelOpen,
} from '../../src/features/webui/client/panelNavigation.ts';
export {
  emitFileSignal,
  emitModeSignal,
  emitSubagentSignal,
  emitToolCallSignal,
  emitToolDoneSignal,
  getSessionHostPanelSignals,
  matchesOpenWhenToken,
  normalizeSignalCandidates,
  resetHostPanelSignals,
} from '../../src/features/webui/client/hostPanelSignals.ts';
export { useWebUIPanels } from '../../src/features/webui/react/useWebUIPanels.tsx';
export { useWebUIPluginPanelTabs } from '../../src/features/webui/react/useWebUIPluginPanelTabs.tsx';
export {
  clearConversationPluginPanelTabs,
  createWebUIPluginPanelTabsStore,
  getWebUIPluginPanelTabsStore,
  setConversationPanelExpanded,
} from '../../src/features/webui/react/pluginPanelTabsStore.ts';
export { chooseWebUIPluginPanel } from '../../src/features/webui/react/pluginPanelTabs.ts';
export * as transfersModule from '../../src/features/webui/transfers/index.ts';
export { WebUIUploadContext } from '../../src/features/webui/renderer/adapters/webuiFileImport/uploadContext.ts';
