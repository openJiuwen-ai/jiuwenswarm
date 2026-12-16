import { componentCatalog } from '../../src/features/webui/catalog/componentCatalog.ts';
import { componentRendererRegistry } from '../../src/features/webui/renderer/adapters/componentRegistry.ts';
import { webUIInstanceKey } from '../../src/features/webui/contracts/normalized.ts';
import { WebUIExtensionRoot, WebUIExtensionSlot, useWebUIPagePublication } from '../../src/features/webuiExtensionsV2/WebUIExtensionRoot.tsx';
import { WebUIRegistry } from '../../src/features/webuiExtensionsV2/webuiRegistry.ts';
import {
  MESSAGE_SLOTS,
  WebUIRenderError,
  pageBinding,
  pageCaller,
  pageInvocation,
  pageSource,
  pageTarget,
  renderPage,
  retainViewAddress,
} from '../../src/features/webuiExtensionsV2/pageInstances.ts';
import { WebUIHost } from '../../src/features/webui/react/WebUIHost.tsx';
import { WebUIPageHost } from '../../src/features/webui/react/WebUINavigation.tsx';
import { WebUIEntryHost } from '../../src/features/webui/react/WebUIEntryHost.tsx';
import { WebUIProvider } from '../../src/features/webui/react/WebUIProvider.tsx';
import { WebUISlotProvider } from '../../src/features/webui/react/WebUISlotProvider.tsx';
import { createWebUIRuntime } from '../../src/features/webui/runtime/index.ts';
import { WebUIPageInstanceError } from '../../src/features/webui/runtime/types.ts';
import { createMockTransport } from '../../src/features/webui/transport/index.ts';
import { createProtocolPipeline } from '../../src/features/webui/protocol/process.ts';
import { writePreference } from '../../src/features/webui/client/preferences.ts';
import { selectSlotInstances } from '../../src/features/webui/react/slotSelection.ts';
import { useWebUIPanels, webUIPanelIdentity } from '../../src/features/webui/react/useWebUIPanels.tsx';
import { useWebUIPluginPanelTabs } from '../../src/features/webui/react/useWebUIPluginPanelTabs.tsx';
import { chooseWebUIPluginPanel } from '../../src/features/webui/react/pluginPanelTabs.ts';
import { WebUIPluginPanelHome } from '../../src/features/webui/react/WebUIPluginPanelHome.tsx';

export {
  MESSAGE_SLOTS,
  WebUIPageInstanceError,
  WebUIRenderError,
  componentCatalog,
  componentRendererRegistry,
  createMockTransport,
  createWebUIRuntime,
  pageBinding,
  pageCaller,
  pageInvocation,
  pageSource,
  pageTarget,
  createProtocolPipeline,
  renderPage,
  retainViewAddress,
  selectSlotInstances,
  useWebUIPagePublication,
  useWebUIPanels,
  useWebUIPluginPanelTabs,
  webUIInstanceKey,
  webUIPanelIdentity,
  chooseWebUIPluginPanel,
  writePreference,
  WebUIEntryHost,
  WebUIPluginPanelHome,
  WebUIExtensionRoot,
  WebUIExtensionSlot,
  WebUIHost,
  WebUIPageHost,
  WebUIProvider,
  WebUIRegistry,
  WebUISlotProvider,
};
