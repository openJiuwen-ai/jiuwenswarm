import { componentCatalog } from '../../src/features/webui/catalog/componentCatalog.ts';
import { componentRendererRegistry } from '../../src/features/webui/renderer/adapters/componentRegistry.ts';
import { webUIInstanceKey } from '../../src/features/webui/contracts/normalized.ts';
import { WebUIHost } from '../../src/features/webui/react/WebUIHost.tsx';
import { WebUIProvider } from '../../src/features/webui/react/WebUIProvider.tsx';
import { createWebUIRuntime } from '../../src/features/webui/runtime/index.ts';
import { getEventSessionId } from '../../src/services/sessionEventGate.ts';
import { webClient } from '../../src/services/webClient.ts';
import { createMockTransport } from '../../src/features/webui/transport/index.ts';
import {
  WebUIExtensionRoot,
  useWebUIExtensionContext,
  useWebUIPagePublication,
} from '../../src/features/webuiExtensionsV2/WebUIExtensionRoot.tsx';
import { pageCaller, pageInvocation, retainViewAddress } from '../../src/features/webuiExtensionsV2/pageInstances.ts';
import { subscribeWsEvents } from '../../src/features/webuiExtensionsV2/pageWsEvents.ts';
import { notifyConversationQueriesChanged, setActiveConversationQuery } from '../../src/features/chatTimeline/conversationQueries.ts';
import { WebUIRegistry } from '../../src/features/webuiExtensionsV2/webuiRegistry.ts';

export {
  createMockTransport,
  WebUIExtensionRoot,
  componentCatalog,
  componentRendererRegistry,
  createWebUIRuntime,
  getEventSessionId,
  pageCaller,
  pageInvocation,
  retainViewAddress,
  subscribeWsEvents,
  notifyConversationQueriesChanged,
  setActiveConversationQuery,
  webClient,
  webUIInstanceKey,
  useWebUIExtensionContext,
  useWebUIPagePublication,
  WebUIHost,
  WebUIProvider,
  WebUIRegistry,
};
